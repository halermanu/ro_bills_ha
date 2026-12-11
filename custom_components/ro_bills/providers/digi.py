"""Digi Romania provider client and adapter (with 2FA & cookie session support).

Portions of this file are derived from open-source Home Assistant custom
integrations originally authored by Cristian Necrea and Marius Onițiu
(HAForgeLabs/utilitati_romania) and published under the MIT License.

Copyright (c) 2026 Cristian Necrea
Copyright (c) 2026 Marius Onițiu
Copyright (c) 2026 RO Bills Contributors
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html import unescape
import json
import logging
import re
from typing import Any
from urllib.parse import urljoin

try:
    import aiohttp
    from yarl import URL
except ImportError:  # pragma: no cover - optional in bare unit test envs
    aiohttp = None  # type: ignore[assignment]
    URL = None  # type: ignore[misc, assignment]

from ..const import (
    CONF_DIGI_ACCOUNT_ID,
    CONF_DIGI_ACCOUNT_LABEL,
    CONF_DIGI_COOKIES,
    CONF_DIGI_HISTORY_LIMIT,
    DEFAULT_DIGI_HISTORY_LIMIT,
    PROVIDER_DIGI,
)
from ..exceptions import (
    RoBillsAccountSelectionRequired,
    RoBillsAuthError,
    RoBillsConnectionError,
    RoBillsParseError,
    RoBillsReauthRequired,
    RoBillsTwoFactorRequired,
)
from ..models import AccountSnapshot, BillRecord, MetricReading, ProviderSnapshot
from ..payment import get_default_payment_profile
from .base import BaseProviderClient

_LOGGER = logging.getLogger(__name__)

DIGI_BASE_URL = "https://www.digi.ro"
DIGI_LOGIN_URL = f"{DIGI_BASE_URL}/auth/login?redirectTo=%2F"
DIGI_TWO_FA_URL = f"{DIGI_BASE_URL}/auth/2fa?redirectTo=%2F"
DIGI_TWO_FA_SEND_URL = f"{DIGI_BASE_URL}/api-post-2fa-send-code"
DIGI_TWO_FA_VALIDATE_URL = f"{DIGI_BASE_URL}/api-post-2fa-validate-code"
DIGI_ADDRESS_SELECT_URL = f"{DIGI_BASE_URL}/auth/address-select?redirectTo=%2F"
DIGI_ADDRESS_CONFIRM_URL = f"{DIGI_BASE_URL}/store/address-confirm-existing"
DIGI_INVOICES_URL = f"{DIGI_BASE_URL}/my-account/invoices"
DIGI_DETAILS_URL = f"{DIGI_BASE_URL}/my-account/invoices/details"

DIGI_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/146.0.0.0 Safari/537.36"
)

RE_INPUT_TAG = re.compile(r"<input[^>]*>", re.I | re.S)
RE_LABEL_FOR = re.compile(r'<label[^>]+for=["\']([^"\']+)["\'][^>]*>(.*?)</label>', re.I | re.S)
RE_ADDRESS_OPTION = re.compile(r'<option[^>]+id=["\'](address-[^"\']+)["\'][^>]*>(.*?)</option>', re.I | re.S)
RE_SCRIPT_CFG = re.compile(r'<script[^>]+id=["\']client-invoices-cfg["\'][^>]*>(.*?)</script>', re.I | re.S)
RE_ROW = re.compile(
    r'<div class=["\']my-account-tbl-row["\'][^>]*data-invoice-address=["\']([^"\']+)["\'][^>]*>\s*'
    r'<div class=["\']my-account-tbl-col date["\']>\s*(.*?)\s*</div>\s*'
    r'<div class=["\']my-account-tbl-col description["\']>\s*(.*?)\s*<span>\s*(.*?)\s*</span>\s*</div>\s*'
    r'<div class=["\']my-account-tbl-col amount["\']>\s*(.*?)\s*</div>',
    re.I | re.S,
)
RE_CURRENT_ROW = re.compile(
    r'<div class=["\']my-account-tbl-row["\'][^>]*data-invoice-address=["\']([^"\']+)["\'][^>]*>\s*'
    r'<div class=["\']my-account-tbl-col select check["\']>\s*'
    r'<button[^>]*data-invoices-id=["\'](\d+)["\'][^>]*>.*?</button>\s*</div>\s*'
    r'<div class=["\']my-account-tbl-col date["\']>\s*(.*?)\s*</div>\s*'
    r'<div class=["\']my-account-tbl-col description["\']>\s*(.*?)\s*<span>\s*(.*?)\s*</span>\s*</div>\s*'
    r'<div class=["\']my-account-tbl-col amount["\']>\s*(.*?)\s*</div>',
    re.I | re.S,
)
RE_DETAILS_TITLE = re.compile(r"Factura\s+([^<]+?)\s+din\s+data\s+de\s+([0-9.\-/]+)", re.I | re.S)
RE_DETAILS_TITLE_TEXT = re.compile(
    r"\bFactura\s+#?\s*((?:[A-Z]{2,}\d{2}\s*(?:nr\.?\s*)?)?\d{5,})\s+din\s+data\s+de\s+([0-9.\-/]+)",
    re.I,
)
RE_DETAILS_OBJECT_NAME = re.compile(r"name=[\"']Factura\s+#?\s*([^\"']+)[\"']", re.I)
RE_PDF = re.compile(r'href=["\']([^"\']*?/my-account/invoices/pdf-download[^"\']+)["\']', re.I)
RE_SERVICE_ROW = re.compile(
    r'<div class=["\']popup-content-item["\']>\s*<div class=["\']name["\']>\s*(.*?)\s*</div>\s*'
    r'<div class=["\']price["\']>\s*(.*?)\s*</div>',
    re.I | re.S,
)
RE_HEX32 = re.compile(r"\b[a-f0-9]{32}\b", re.I)
RE_PHONE_PARAM = re.compile(r'(?:phone|form-phone-number-confirm|phone-number-confirm)[^a-f0-9]{0,40}([a-f0-9]{32})', re.I | re.S)
RE_SELECT_BLOCK = re.compile(r'<select[^>]*(?:id|name)=["\']([^"\']+)["\'][^>]*>(.*?)</select>', re.I | re.S)
RE_OPTION_TAG = re.compile(r'<option[^>]*value=["\']([^"\']*)["\'][^>]*>(.*?)</option>', re.I | re.S)
RE_LABEL_VALUE_MONEY = re.compile(r'>\s*(Total|Rest)\s*<.*?>\s*([0-9]+(?:(?:[.,]|&period;)[0-9]{2})?)\s*LEI', re.I | re.S)
RE_LABEL_VALUE_TEXT = re.compile(r'>\s*Status\s*<.*?>\s*([^<]+)', re.I | re.S)


@dataclass(slots=True)
class TwoFactorOption:
    value: str
    label: str


@dataclass(slots=True)
class TwoFactorContext:
    methods: dict[str, dict[str, Any]]
    html: str
    selections: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class AddressOption:
    value: str
    label: str


@dataclass(slots=True)
class DigiInvoiceSummary:
    invoice_id: str
    address_key: str
    address: str
    issue_date: str
    due_date: str
    description: str
    amount: float | None


@dataclass(slots=True)
class DigiInvoiceDetail:
    invoice_id: str
    invoice_number: str | None
    issue_date: str | None
    due_date: str | None
    total: float | None
    rest: float | None
    status: str | None
    pdf_url: str | None
    services: list[dict[str, Any]] = field(default_factory=list)


def _parse_digi_date(val: str | None) -> date | None:
    if not val:
        return None
    clean = str(val).strip()
    for fmt in ("%d.%m.%Y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(clean, fmt).date()
        except ValueError:
            continue
    return None


class DigiApiClient:
    """Async HTML/session client for Digi Romania (digi.ro)."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        if aiohttp is None:
            self._session = None
        else:
            connector = session.connector
            if connector is None:
                raise RoBillsConnectionError("HTTP session connector is unavailable for Digi")

            self._session = aiohttp.ClientSession(
                connector=connector,
                connector_owner=False,
                cookie_jar=aiohttp.CookieJar(),
                timeout=session.timeout,
            )
        self._default_headers = {
            "User-Agent": DIGI_USER_AGENT,
            "Accept-Language": "ro-RO,ro;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": DIGI_BASE_URL,
            "Origin": DIGI_BASE_URL,
        }

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _request(self, method: str, url: str, **kwargs: Any) -> aiohttp.ClientResponse:
        headers = dict(self._default_headers)
        headers.update(kwargs.pop("headers", {}))
        try:
            return await self._session.request(method, url, headers=headers, **kwargs)
        except TimeoutError as err:
            raise RoBillsConnectionError(f"Digi timeout requesting {url}") from err
        except aiohttp.ClientError as err:
            raise RoBillsConnectionError(f"Digi connection error requesting {url}: {err}") from err

    def export_cookies(self) -> list[dict[str, Any]]:
        if self._session is None:
            return []
        return [
            {
                "key": c.key,
                "value": c.value,
                "domain": c["domain"],
                "path": c["path"],
                "secure": bool(c["secure"]),
                "expires": c["expires"],
            }
            for c in self._session.cookie_jar
        ]

    def import_cookies(self, cookies: list[dict[str, Any]] | None) -> None:
        if self._session is None or URL is None:
            return
        jar = self._session.cookie_jar
        jar.clear()
        if not cookies:
            return
        for item in cookies:
            domain = str(item.get("domain", "")).strip()
            key = str(item.get("key", "")).strip()
            value = str(item.get("value", ""))
            if not domain or not key:
                continue
            jar.update_cookies({key: value}, response_url=URL(f"https://{domain.lstrip('.')}"))

    async def begin_login(self, email: str, password: str) -> tuple[str, str]:
        self._session.cookie_jar.clear()
        payload = {
            "signin-input-app": "0",
            "signin-input-email": email,
            "signin-input-password": password,
            "signin-submit-button": "",
        }
        resp = await self._request(
            "POST",
            DIGI_LOGIN_URL,
            data=payload,
            allow_redirects=True,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        text = await resp.text(errors="ignore")
        final_url = str(resp.url)
        if "auth/login" in final_url and "2fa" not in final_url:
            raise RoBillsAuthError("Invalid Digi credentials")
        return final_url, text

    async def get_2fa_context(self, html: str | None = None) -> TwoFactorContext:
        if html is None:
            resp = await self._request("GET", DIGI_TWO_FA_URL, allow_redirects=True)
            html = await resp.text(errors="ignore")
        methods = self._parse_2fa_context(html)
        if not methods:
            raise RoBillsTwoFactorRequired("Could not parse Digi 2FA options")
        return TwoFactorContext(methods=methods, html=html)

    def _parse_2fa_context(self, html: str) -> dict[str, dict[str, Any]]:
        methods: dict[str, dict[str, Any]] = {}
        hidden = self._extract_hidden_inputs(html)
        html_lower = html.lower()

        phone_value: str | None = None
        for key in ("form-phone-number-confirm", "phone", "phone-number-confirm", "form_phone_number_confirm"):
            v = hidden.get(key)
            if v and RE_HEX32.fullmatch(v):
                phone_value = v
                break
        if not phone_value:
            m = RE_PHONE_PARAM.search(html)
            if m:
                phone_value = m.group(1)

        sms_candidates = self._extract_select_options(
            html,
            "form-my-account-2fa-send-phone",
            "phone",
            "phone-number-confirm",
            "form-phone-number-confirm",
        )
        if not phone_value and ("trimite sms" in html_lower or "codul primit prin sms" in html_lower):
            tokens = list(dict.fromkeys(RE_HEX32.findall(html)))
            if len(tokens) == 1:
                phone_value = tokens[0]

        if phone_value or sms_candidates:
            sms_method: dict[str, Any] = {
                "send_url": DIGI_TWO_FA_SEND_URL,
                "send_payload": {"action": "myAccount2FASend"},
                "validate_payload": {"action": "myAccount2FAVerify"},
            }
            if phone_value:
                sms_method["default_target"] = phone_value
            if sms_candidates:
                sms_method["target_options"] = [{"value": o.value, "label": o.label} for o in sms_candidates]
            methods["sms"] = sms_method

        email_candidates = {
            k: v for k, v in hidden.items() if ("mail" in k.lower() or "email" in k.lower()) and v
        }
        if email_candidates:
            k, v = next(iter(email_candidates.items()))
            methods["email"] = {
                "send_url": DIGI_TWO_FA_SEND_URL,
                "send_payload": {"action": "myAccount2FASend", k: v},
                "validate_payload": {"action": "myAccount2FAVerify", k: v},
            }
        return methods

    async def send_2fa_code(self, context: TwoFactorContext, method: str, target_value: str | None = None) -> None:
        selected = context.methods.get(method)
        if not selected:
            raise RoBillsTwoFactorRequired(f"2FA method '{method}' unavailable")

        payload = dict(selected["send_payload"])
        target_options = selected.get("target_options") or []
        default_target = selected.get("default_target")

        if method == "sms" and (target_options or default_target):
            resolved = (target_value or default_target or "").strip()
            if not resolved and len(target_options) == 1:
                resolved = str(target_options[0].get("value") or "").strip()
            if not resolved:
                raise RoBillsTwoFactorRequired("SMS 2FA target required")
            payload["phone"] = resolved
            context.selections[method] = resolved

        resp = await self._request(
            "POST",
            selected["send_url"],
            data=payload,
            allow_redirects=True,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        )
        if resp.status >= 400:
            raise RoBillsTwoFactorRequired(f"Failed to send 2FA code: HTTP {resp.status}")

    async def validate_2fa_code(self, context: TwoFactorContext, method: str, code: str) -> tuple[str, str]:
        selected = context.methods.get(method)
        if not selected:
            raise RoBillsTwoFactorRequired(f"2FA method '{method}' unavailable")
        payload = dict(selected["validate_payload"])
        chosen_target = context.selections.get(method) or selected.get("default_target")
        if method == "sms" and chosen_target:
            payload["phone"] = chosen_target
        payload["code"] = code.strip()

        resp = await self._request(
            "POST",
            DIGI_TWO_FA_VALIDATE_URL,
            data=payload,
            allow_redirects=True,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        )
        raw = await resp.text(errors="ignore")
        if resp.status >= 400:
            raise RoBillsTwoFactorRequired(f"2FA verification failed: HTTP {resp.status}")
        try:
            data = json.loads(raw) if raw else {}
            if isinstance(data, dict) and not data.get("success", True):
                raise RoBillsTwoFactorRequired(data.get("message") or "Invalid verification code")
        except json.JSONDecodeError:
            pass

        follow = await self._request("GET", DIGI_ADDRESS_SELECT_URL, allow_redirects=True)
        html = await follow.text(errors="ignore")
        return str(follow.url), html

    async def get_address_options(self, html: str | None = None) -> list[AddressOption]:
        if html is None:
            resp = await self._request("GET", DIGI_ADDRESS_SELECT_URL, allow_redirects=True)
            html = await resp.text(errors="ignore")
        options = self._extract_radio_options(html)
        if not options:
            for _, label in RE_ADDRESS_OPTION.findall(html):
                clean = self._clean_text(label)
                if clean and clean.lower() != "toate adresele":
                    options.append(AddressOption(value="", label=clean))
        return options

    async def confirm_address(self, address_id: str) -> None:
        resp = await self._request(
            "POST",
            DIGI_ADDRESS_CONFIRM_URL,
            data={"address": address_id, "order-btn-id": ""},
            allow_redirects=True,
            headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        )
        if resp.status >= 400:
            raise RoBillsAccountSelectionRequired(f"Digi address selection failed: HTTP {resp.status}")

    async def async_fetch_invoices(self, history_limit: int = DEFAULT_DIGI_HISTORY_LIMIT) -> list[dict[str, Any]]:
        resp = await self._request("GET", DIGI_INVOICES_URL, allow_redirects=True)
        html = await resp.text(errors="ignore")
        final_url = str(resp.url)
        if "/auth/login" in final_url or "/auth/2fa" in final_url or "/auth/address-select" in final_url:
            raise RoBillsReauthRequired("Digi session expired and requires 2FA re-authentication")

        parsed = self.parse_invoice_page(html)
        rows: list[DigiInvoiceSummary] = parsed["rows"]
        if not rows:
            return []

        ids_by_addr: dict[str, list[str]] = {}
        for row in rows:
            bucket = ids_by_addr.setdefault(row.address_key, [])
            if len(bucket) < history_limit:
                bucket.append(row.invoice_id)

        details: dict[str, DigiInvoiceDetail] = {}
        for inv_id in {inv for ids in ids_by_addr.values() for inv in ids}:
            details[inv_id] = await self._fetch_invoice_details(inv_id)
            await asyncio.sleep(0.1)

        items: list[dict[str, Any]] = []
        for row in rows:
            detail = details.get(row.invoice_id)
            if detail is None:
                continue
            items.append(
                {
                    "invoice_id": row.invoice_id,
                    "address_key": row.address_key,
                    "address": row.address,
                    "issue_date": detail.issue_date or row.issue_date,
                    "due_date": detail.due_date or row.due_date,
                    "description": row.description,
                    "amount": detail.total if detail.total is not None else row.amount,
                    "rest": detail.rest if detail.rest is not None else 0.0,
                    "status": detail.status,
                    "invoice_number": detail.invoice_number,
                    "pdf_url": detail.pdf_url,
                    "services": detail.services,
                }
            )
        return items

    async def _fetch_invoice_details(self, invoice_id: str) -> DigiInvoiceDetail:
        resp = await self._request(
            "POST",
            DIGI_DETAILS_URL,
            data={"invoiceId": invoice_id},
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        html = await resp.text(errors="ignore")
        if resp.status >= 400:
            raise RoBillsParseError(f"Failed to fetch Digi invoice details {invoice_id}: HTTP {resp.status}")
        return self.parse_invoice_detail_html(invoice_id, html)

    @classmethod
    def parse_invoice_detail_html(cls, invoice_id: str, html: str) -> DigiInvoiceDetail:
        html_unescaped = unescape(html)
        details_text = cls._html_to_text(html_unescaped)
        title_match = RE_DETAILS_TITLE_TEXT.search(details_text) or RE_DETAILS_TITLE.search(html_unescaped)
        obj_title_match = RE_DETAILS_OBJECT_NAME.search(html_unescaped)
        pdf_match = RE_PDF.search(html_unescaped)

        money_map = {
            cls._clean_text(label).lower(): cls._parse_money(value)
            for label, value in RE_LABEL_VALUE_MONEY.findall(html)
        }
        status_match = RE_LABEL_VALUE_TEXT.search(html_unescaped)

        services = [
            {"name": cls._clean_text(raw_name), "amount": cls._parse_money(cls._clean_text(raw_price))}
            for raw_name, raw_price in RE_SERVICE_ROW.findall(html_unescaped)
        ]

        invoice_number = None
        issue_date = None
        if title_match:
            invoice_number = cls._normalize_invoice_number(title_match.group(1))
            issue_date = cls._clean_text(title_match.group(2))
        if not invoice_number and obj_title_match:
            invoice_number = cls._normalize_invoice_number(obj_title_match.group(1))
        if invoice_number and invoice_number.strip() == str(invoice_id).strip():
            invoice_number = None

        return DigiInvoiceDetail(
            invoice_id=invoice_id,
            invoice_number=invoice_number,
            issue_date=issue_date,
            due_date=None,
            total=money_map.get("total"),
            rest=money_map.get("rest"),
            status=cls._clean_text(status_match.group(1)) if status_match else None,
            pdf_url=urljoin(DIGI_BASE_URL, unescape(pdf_match.group(1))) if pdf_match else None,
            services=services,
        )

    @classmethod
    def parse_invoice_page(cls, html: str) -> dict[str, Any]:
        addresses = {key: cls._clean_text(label) for key, label in RE_ADDRESS_OPTION.findall(html)}
        rows: list[DigiInvoiceSummary] = []

        current_html = cls._extract_section(html, "Facturi curente", "Facturi achitate")
        current_ids: list[str] = []
        if current_html:
            for address_key, inv_id, issue_dt, desc, due_dt, amt_txt in RE_CURRENT_ROW.findall(current_html):
                current_ids.append(str(inv_id))
                rows.append(
                    DigiInvoiceSummary(
                        invoice_id=str(inv_id),
                        address_key=address_key,
                        address=addresses.get(address_key, address_key.replace("address-", "").replace("_", " ")),
                        issue_date=cls._clean_text(issue_dt),
                        due_date=cls._clean_text(due_dt),
                        description=cls._clean_text(desc),
                        amount=cls._parse_money(amt_txt),
                    )
                )

        archive_html = cls._extract_section(html, "Facturi achitate", None)
        cfg_match = RE_SCRIPT_CFG.search(html)
        archive_ids: list[str] = []
        if cfg_match:
            try:
                cfg = json.loads(unescape(cfg_match.group(1).strip()))
                all_ids = [str(item["id"]) for item in cfg if isinstance(item, dict) and item.get("id")]
                remaining_current = list(current_ids)
                for inv_id in all_ids:
                    if inv_id in remaining_current:
                        remaining_current.remove(inv_id)
                        continue
                    archive_ids.append(inv_id)
            except json.JSONDecodeError as err:
                raise RoBillsParseError("Invalid Digi invoice config JSON") from err

        archive_matches = list(RE_ROW.findall(archive_html if archive_html else html))
        for idx, (address_key, issue_dt, desc, due_dt, amt_txt) in enumerate(archive_matches):
            if idx >= len(archive_ids):
                break
            rows.append(
                DigiInvoiceSummary(
                    invoice_id=archive_ids[idx],
                    address_key=address_key,
                    address=addresses.get(address_key, address_key.replace("address-", "").replace("_", " ")),
                    issue_date=cls._clean_text(issue_dt),
                    due_date=cls._clean_text(due_dt),
                    description=cls._clean_text(desc),
                    amount=cls._parse_money(amt_txt),
                )
            )
        return {"rows": rows, "addresses": addresses}

    @staticmethod
    def _parse_attrs(tag: str) -> dict[str, str]:
        attrs: dict[str, str] = {}
        for k, v1, v2, v3 in re.findall(r'(\w+(?:-\w+)*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', tag, re.I):
            attrs[k.lower()] = v1 or v2 or v3 or ""
        return attrs

    def _extract_hidden_inputs(self, html: str) -> dict[str, str]:
        hidden: dict[str, str] = {}
        for tag in RE_INPUT_TAG.findall(html):
            attrs = self._parse_attrs(tag)
            if attrs.get("type", "").lower() == "hidden" and attrs.get("name"):
                hidden[attrs["name"]] = attrs.get("value", "")
        return hidden

    def _extract_select_options(self, html: str, *candidate_names: str) -> list[TwoFactorOption]:
        candidates = {n.lower() for n in candidate_names if n}
        options: list[TwoFactorOption] = []
        for sel_name, sel_body in RE_SELECT_BLOCK.findall(html):
            if candidates and sel_name.lower() not in candidates:
                continue
            for val, label_html in RE_OPTION_TAG.findall(sel_body):
                cv, cl = (val or "").strip(), self._clean_text(label_html)
                if cv and cl:
                    options.append(TwoFactorOption(value=cv, label=cl))
        return options

    def _extract_radio_options(self, html: str) -> list[AddressOption]:
        labels = {k: self._clean_text(v) for k, v in RE_LABEL_FOR.findall(html)}
        options: list[AddressOption] = []
        for tag in RE_INPUT_TAG.findall(html):
            attrs = self._parse_attrs(tag)
            if attrs.get("type", "").lower() == "radio":
                val = attrs.get("value", "")
                label = labels.get(attrs.get("id", ""), "")
                if val and label:
                    options.append(AddressOption(value=val, label=label))
        return options

    @staticmethod
    def _parse_money(text: str | None) -> float | None:
        if text is None:
            return None
        clean = re.sub(r"[^0-9,.\-]", "", unescape(text).strip())
        if not clean:
            return None
        if "," in clean and "." in clean:
            clean = clean.replace(".", "").replace(",", ".") if clean.rfind(",") > clean.rfind(".") else clean.replace(",", "")
        elif "," in clean:
            clean = clean.replace(",", ".")
        elif "." not in clean:
            try:
                return int(clean) / 100
            except ValueError:
                return None
        try:
            return float(clean)
        except ValueError:
            return None

    @staticmethod
    def _html_to_text(html: str) -> str:
        text = re.sub(r"<br\s*/?>", " ", html, flags=re.I)
        text = re.sub(r"</(?:div|p|li|tr|td|th|h[1-6])>", " ", text, flags=re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", unescape(text)).strip()

    @staticmethod
    def _normalize_invoice_number(value: str | None) -> str | None:
        text = re.sub(r"\s+", " ", unescape(str(value or ""))).strip()
        if not text:
            return None
        return re.sub(r"\bnr\.?\s+", "", text, flags=re.I).strip() or None

    @staticmethod
    def _clean_text(text: str) -> str:
        return re.sub(r"\s+", " ", unescape(text)).strip()

    @staticmethod
    def _extract_section(html: str, start_marker: str, end_marker: str | None) -> str:
        idx = html.find(start_marker)
        if idx == -1:
            return ""
        sliced = html[idx:]
        if end_marker:
            end_idx = sliced.find(end_marker)
            if end_idx != -1:
                return sliced[:end_idx]
        return sliced


class DigiProviderClient(BaseProviderClient):
    """Provider connector for Digi Romania."""

    provider_key = PROVIDER_DIGI
    display_name = "Digi"

    def __init__(self, *, session: Any, username: str, password: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(session=session, username=username, password=password, options=options)
        self.api = DigiApiClient(session=session)
        saved_cookies = self.options.get(CONF_DIGI_COOKIES)
        if isinstance(saved_cookies, list) and saved_cookies:
            self.api.import_cookies(saved_cookies)

    async def async_close(self) -> None:
        await self.api.close()

    def export_cookies(self) -> list[dict[str, Any]]:
        return self.api.export_cookies()

    async def async_validate(self) -> str:
        history_limit = int(self.options.get(CONF_DIGI_HISTORY_LIMIT, DEFAULT_DIGI_HISTORY_LIMIT))
        items = await self.api.async_fetch_invoices(history_limit=history_limit)
        if not items:
            return self.options.get(CONF_DIGI_ACCOUNT_ID) or self.username
        return str(self.options.get(CONF_DIGI_ACCOUNT_ID) or items[0].get("address_key") or self.username)

    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        history_limit = int(self.options.get(CONF_DIGI_HISTORY_LIMIT, DEFAULT_DIGI_HISTORY_LIMIT))
        items = await self.api.async_fetch_invoices(history_limit=history_limit)
        profile = get_default_payment_profile(PROVIDER_DIGI)
        account_id_cfg = str(self.options.get(CONF_DIGI_ACCOUNT_ID) or "").strip()
        account_label_cfg = str(self.options.get(CONF_DIGI_ACCOUNT_LABEL) or "").strip()

        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            grouped.setdefault(str(item.get("address_key") or "default"), []).append(item)

        accounts: list[AccountSnapshot] = []
        bills: list[BillRecord] = []
        today = date.today()

        for addr_key, addr_items in grouped.items():
            addr_label = str(addr_items[0].get("address") or account_label_cfg or addr_key)
            acc_id = f"{account_id_cfg}_{addr_key}" if account_id_cfg else addr_key
            acc_bills: list[BillRecord] = []
            for item in addr_items:
                inv_id = str(item.get("invoice_number") or item.get("invoice_id") or "")
                amt = item.get("amount")
                rest = float(item.get("rest") or 0.0)
                issue_dt = _parse_digi_date(item.get("issue_date"))
                due_dt = _parse_digi_date(item.get("due_date"))
                raw_status = str(item.get("status") or "").lower()
                if rest > 0 or "neach" in raw_status:
                    status = "overdue" if due_dt and due_dt < today else "unpaid"
                elif raw_status:
                    status = "paid"
                else:
                    status = "paid" if rest <= 0 else "unpaid"

                acc_bills.append(
                    BillRecord(
                        bill_key=f"{PROVIDER_DIGI}:{acc_id}:{item.get('invoice_id')}",
                        provider=PROVIDER_DIGI,
                        provider_name=self.display_name,
                        account_id=acc_id,
                        account_label=addr_label,
                        contract_id=account_id_cfg or addr_key,
                        invoice_id=inv_id,
                        title=str(item.get("description") or f"Factură Digi {inv_id}"),
                        amount=float(amt) if amt is not None else None,
                        remaining_amount=round(rest, 2),
                        currency="RON",
                        issue_date=issue_dt,
                        due_date=due_dt,
                        status=status,
                        category="telecom",
                        pdf_url=item.get("pdf_url"),
                        payment_url=profile.payment_url,
                        beneficiary=profile.beneficiary,
                        source="api",
                        extra={"services": item.get("services") or []},
                    )
                )

            bills.extend(acc_bills)
            unpaid = [b for b in acc_bills if b.effective_status(today) in {"unpaid", "overdue"}]
            due_dates = [b.due_date for b in unpaid if b.due_date is not None]
            accounts.append(
                AccountSnapshot(
                    account_id=acc_id,
                    label=addr_label,
                    provider=self.provider_key,
                    provider_name=self.display_name,
                    contract_id=account_id_cfg or addr_key,
                    address=addr_label,
                    category="telecom",
                    balance=round(sum(b.effective_remaining() for b in unpaid), 2),
                    unpaid_count=len(unpaid),
                    next_due_date=min(due_dates) if due_dates else None,
                )
            )

        total_due = round(sum(a.balance or 0.0 for a in accounts), 2)
        metrics = [
            MetricReading(key="balance_due", value=total_due, unit="RON"),
            MetricReading(key="addresses_count", value=len(accounts), unit="buc"),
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
            extra={"refreshed_cookies": self.export_cookies()},
        )
