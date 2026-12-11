"""Async-safe IMAP invoice collector for Vodafone, NN, Allianz-Țiriac, and custom providers."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from email import message_from_bytes
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
import imaplib
import logging
from typing import Any

from ..const import (
    CONF_CUSTOM_EMAIL_RULES,
    CONF_IMAP_FOLDER,
    CONF_IMAP_HOST,
    CONF_IMAP_LOOKBACK_DAYS,
    CONF_IMAP_PORT,
    CONF_IMAP_PROVIDERS,
    DEFAULT_IMAP_FOLDER,
    DEFAULT_IMAP_LOOKBACK_DAYS,
    DEFAULT_IMAP_PORT,
    EMAIL_SUPPORTED_PROVIDERS,
    PROVIDER_EMAIL_IMAP,
)
from ..exceptions import RoBillsAuthError, RoBillsConnectionError
from ..models import AccountSnapshot, BillRecord, MetricReading, ProviderSnapshot
from .base import BaseProviderClient
from .email_parsers import (
    CustomEmailRule,
    EmailAttachment,
    EmailMessageInput,
    ParsedEmailEvent,
    parse_email_message,
    should_fetch_email_headers,
)

_LOGGER = logging.getLogger(__name__)


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, encoding in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(encoding or "utf-8", errors="ignore"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def _parse_email_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).date()
    except Exception:
        return None


def _extract_mime_parts(msg: Message) -> tuple[str, str, list[EmailAttachment]]:
    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[EmailAttachment] = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            filename = _decode_mime_header(part.get_filename())
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            if "attachment" in disp or filename.lower().endswith(".pdf") or ctype == "application/pdf":
                attachments.append(
                    EmailAttachment(
                        filename=filename or "attachment.pdf",
                        content_type=ctype,
                        data=payload,
                    )
                )
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="ignore")
            if ctype == "text/plain":
                text_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            ctype = (msg.get_content_type() or "text/plain").lower()
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="ignore")
            if ctype == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)

    return "\n".join(text_parts), "\n".join(html_parts), attachments


def parse_custom_rules(raw: Any) -> list[CustomEmailRule]:
    """Parse optional custom email parser rules from config/options."""
    if not isinstance(raw, list):
        return []
    rules: list[CustomEmailRule] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        sender_contains = str(item.get("sender_contains") or "").strip()
        if not sender_contains:
            continue
        rules.append(
            CustomEmailRule(
                provider_id=str(item.get("provider_id") or f"custom_email_{idx + 1}").strip(),
                display_name=str(item.get("display_name") or sender_contains).strip(),
                sender_contains=sender_contains,
                subject_contains=str(item.get("subject_contains") or "").strip(),
                category=str(item.get("category") or "other").strip(),
                payment_url=item.get("payment_url"),
                iban=item.get("iban"),
                beneficiary=item.get("beneficiary"),
            )
        )
    return rules


def reconcile_email_events(events: list[ParsedEmailEvent]) -> list[BillRecord]:
    """Combine parsed bills and payment confirmation events from an inbox scan."""
    bills_by_key: dict[str, BillRecord] = {}
    confirmations: list[ParsedEmailEvent] = []

    for ev in events:
        if ev.kind == "bill" and ev.bill is not None:
            bills_by_key[ev.bill.bill_key] = ev.bill
        elif ev.kind == "payment_confirmation":
            confirmations.append(ev)

    for conf in confirmations:
        for bill in bills_by_key.values():
            if bill.provider != conf.provider:
                continue
            inv_match = conf.invoice_id and bill.invoice_id and conf.invoice_id.lower() == bill.invoice_id.lower()
            contract_match = conf.contract_id and bill.contract_id and conf.contract_id.lower() == bill.contract_id.lower()
            amt_match = (
                conf.paid_amount is not None
                and bill.amount is not None
                and abs(conf.paid_amount - bill.amount) <= 0.05
            )
            if inv_match or (contract_match and amt_match):
                bill.status = "paid"
                bill.remaining_amount = 0.0
                if conf.paid_date and not bill.paid_at:
                    bill.paid_at = conf.paid_date.isoformat()

    return list(bills_by_key.values())


class ImapEmailProviderClient(BaseProviderClient):
    """IMAP email invoice collector wrapping synchronous imaplib in executor."""

    provider_key = PROVIDER_EMAIL_IMAP
    display_name = "Email Invoices (IMAP)"

    def __init__(
        self,
        *,
        session: Any,
        username: str,
        password: str,
        options: dict[str, Any] | None = None,
        hass: Any = None,
    ) -> None:
        super().__init__(session=session, username=username, password=password, options=options)
        self.hass = hass

    async def _run_sync(self, func: Any, *args: Any) -> Any:
        if self.hass is not None and hasattr(self.hass, "async_add_executor_job"):
            return await self.hass.async_add_executor_job(func, *args)
        return await asyncio.to_thread(func, *args)

    def _imap_host(self) -> str:
        return str(self.options.get(CONF_IMAP_HOST) or "imap.gmail.com").strip()

    def _imap_port(self) -> int:
        return int(self.options.get(CONF_IMAP_PORT) or DEFAULT_IMAP_PORT)

    def _imap_folder(self) -> str:
        return str(self.options.get(CONF_IMAP_FOLDER) or DEFAULT_IMAP_FOLDER).strip()

    def _lookback_days(self) -> int:
        return int(self.options.get(CONF_IMAP_LOOKBACK_DAYS) or DEFAULT_IMAP_LOOKBACK_DAYS)

    def _enabled_providers(self) -> set[str]:
        configured = self.options.get(CONF_IMAP_PROVIDERS)
        if isinstance(configured, list) and configured:
            return {str(p) for p in configured}
        return set(EMAIL_SUPPORTED_PROVIDERS)

    def _validate_sync(self) -> str:
        host = self._imap_host()
        port = self._imap_port()
        folder = self._imap_folder()
        try:
            with imaplib.IMAP4_SSL(host, port, timeout=20) as client:
                client.login(self.username, self.password)
                typ, _ = client.select(folder, readonly=True)
                if typ != "OK":
                    raise RoBillsConnectionError(f"IMAP folder '{folder}' could not be opened")
                client.logout()
        except imaplib.IMAP4.error as err:
            raise RoBillsAuthError(f"IMAP authentication failed: {err}") from err
        except OSError as err:
            raise RoBillsConnectionError(f"IMAP connection error to {host}:{port}: {err}") from err
        return f"{self.username}@{host}"

    def _fetch_and_parse_sync(self) -> list[BillRecord]:
        host = self._imap_host()
        port = self._imap_port()
        folder = self._imap_folder()
        since_date = (date.today() - timedelta(days=self._lookback_days())).strftime("%d-%b-%Y")
        enabled = self._enabled_providers()
        custom_rules = parse_custom_rules(self.options.get(CONF_CUSTOM_EMAIL_RULES))

        events: list[ParsedEmailEvent] = []
        try:
            with imaplib.IMAP4_SSL(host, port, timeout=30) as client:
                client.login(self.username, self.password)
                typ, _ = client.select(folder, readonly=True)
                if typ != "OK":
                    raise RoBillsConnectionError(f"IMAP folder '{folder}' could not be opened")

                status, data = client.search(None, f'(SINCE "{since_date}")')
                if status != "OK" or not data or not data[0]:
                    return []

                msg_ids = data[0].split()
                # Process newest 250 messages at most to stay snappy
                for msg_num in reversed(msg_ids[-250:]):
                    h_stat, h_data = client.fetch(msg_num, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
                    if h_stat != "OK" or not h_data or not isinstance(h_data[0], tuple):
                        continue
                    hdr_msg = message_from_bytes(h_data[0][1])
                    sender = _decode_mime_header(hdr_msg.get("From"))
                    subject = _decode_mime_header(hdr_msg.get("Subject"))
                    if not should_fetch_email_headers(sender, subject, enabled, custom_rules):
                        continue

                    f_stat, f_data = client.fetch(msg_num, "(RFC822)")
                    if f_stat != "OK" or not f_data or not isinstance(f_data[0], tuple):
                        continue
                    full_msg = message_from_bytes(f_data[0][1])
                    text_body, html_body, attachments = _extract_mime_parts(full_msg)
                    parsed = parse_email_message(
                        EmailMessageInput(
                            message_id=str(full_msg.get("Message-ID") or msg_num.decode(errors="ignore")),
                            sender=_decode_mime_header(full_msg.get("From")) or sender,
                            subject=_decode_mime_header(full_msg.get("Subject")) or subject,
                            received_date=_parse_email_date(full_msg.get("Date")),
                            text_body=text_body,
                            html_body=html_body,
                            attachments=attachments,
                        ),
                        enabled_providers=enabled,
                        custom_rules=custom_rules,
                    )
                    if parsed is not None:
                        events.append(parsed)
                client.logout()
        except imaplib.IMAP4.error as err:
            raise RoBillsAuthError(f"IMAP authentication failed: {err}") from err
        except OSError as err:
            raise RoBillsConnectionError(f"IMAP connection failed: {err}") from err

        return reconcile_email_events(events)

    async def async_validate(self) -> str:
        return await self._run_sync(self._validate_sync)

    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        bills = await self._run_sync(self._fetch_and_parse_sync)
        accounts_map: dict[str, AccountSnapshot] = {}
        today = date.today()

        for bill in bills:
            acc = accounts_map.get(bill.account_id)
            if acc is None:
                acc = AccountSnapshot(
                    account_id=bill.account_id,
                    label=bill.account_label,
                    provider=bill.provider,
                    provider_name=bill.provider_name,
                    contract_id=bill.contract_id,
                    category=bill.category,
                    balance=0.0,
                    unpaid_count=0,
                )
                accounts_map[bill.account_id] = acc

            if bill.effective_status(today) in {"unpaid", "overdue"}:
                acc.unpaid_count += 1
                if (bill.currency or "RON").upper() == "RON":
                    acc.balance = round((acc.balance or 0.0) + bill.effective_remaining(), 2)
                if bill.due_date and (acc.next_due_date is None or bill.due_date < acc.next_due_date):
                    acc.next_due_date = bill.due_date

        accounts = list(accounts_map.values())
        total_due = round(sum(a.balance or 0.0 for a in accounts), 2)
        metrics = [
            MetricReading(key="balance_due", value=total_due, unit="RON"),
            MetricReading(key="invoices_count", value=len(bills), unit="buc"),
        ]
        bills.sort(key=lambda b: b.issue_date or date.min, reverse=True)
        return ProviderSnapshot(
            provider=self.provider_key,
            provider_name=self.display_name,
            accounts=accounts,
            bills=bills,
            metrics=metrics,
            fetched_at=datetime.now(tz=UTC).isoformat(),
        )
