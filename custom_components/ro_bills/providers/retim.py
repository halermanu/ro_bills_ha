"""RETIM Ecologic Service provider client and adapter.

Portions of this file are derived from open-source Home Assistant custom
integrations originally authored by Cristian Necrea and Marius Onițiu
(HAForgeLabs/utilitati_romania) and published under the MIT License.

Copyright (c) 2026 Cristian Necrea
Copyright (c) 2026 Marius Onițiu
Copyright (c) 2026 RO Bills Contributors
"""

from __future__ import annotations

from datetime import UTC, date, datetime
import logging
from typing import Any
from urllib.parse import urljoin

try:
    import aiohttp
except ImportError:  # pragma: no cover - optional in bare unit test envs
    aiohttp = None  # type: ignore[assignment]

from ..const import PROVIDER_RETIM
from ..exceptions import RoBillsAuthError, RoBillsConnectionError, RoBillsParseError
from ..models import AccountSnapshot, BillRecord, MetricReading, ProviderSnapshot
from ..payment import get_default_payment_profile
from .base import BaseProviderClient

_LOGGER = logging.getLogger(__name__)

RETIM_BASE_URL = "https://cp.retim.ro"
RETIM_API_URL = f"{RETIM_BASE_URL}/api"
RETIM_ORIGIN = "https://retim.ro"

ENDPOINT_LOGIN = "/auth/login"
ENDPOINT_USER = "/user"
ENDPOINT_INVOICES = "/invoices"
ENDPOINT_CUSTOMERS = "/customers"
ENDPOINT_CUSTOMER_SYNC = "/customer/sync"
ENDPOINT_CARD_PAYMENTS = "/card-payments"
ENDPOINT_PAYMENTS = "/payments"

RETIM_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/148.0.0.0 Safari/537.36"
)


class RetimApiError(Exception):
    """Base RETIM API error."""


class RetimAuthError(RetimApiError):
    """RETIM authentication failure."""


class RetimConnectionError(RetimApiError):
    """RETIM connection/timeout failure."""


class RetimResponseError(RetimApiError):
    """RETIM unexpected response failure."""


def _first_val(obj: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in obj and obj.get(key) not in (None, ""):
            return obj.get(key)
    return None


def _first_text(obj: dict[str, Any], *keys: str, deep: bool = False) -> str | None:
    val = _first_val(obj, *keys)
    if val not in (None, ""):
        return str(val).strip()
    if deep:
        for item in obj.values():
            if isinstance(item, dict):
                found = _first_text(item, *keys, deep=True)
                if found:
                    return found
            elif isinstance(item, list):
                for sub in item:
                    if isinstance(sub, dict):
                        found = _first_text(sub, *keys, deep=True)
                        if found:
                            return found
    return None


def _extract_list(resp: Any) -> list[dict[str, Any]]:
    if isinstance(resp, list):
        return [item for item in resp if isinstance(item, dict)]
    if not isinstance(resp, dict):
        return []
    for key in ("data", "docs", "items", "results", "records", "invoices", "customers", "payments"):
        val = resp.get(key)
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict)]
        if isinstance(val, dict):
            nested = _extract_list(val)
            if nested:
                return nested
    return []


def _safe_float(val: Any) -> float | None:
    if val in (None, "", "null") or isinstance(val, bool):
        return None
    try:
        if isinstance(val, str):
            text = val.upper().replace("RON", "").replace("LEI", "").replace(" ", "").strip()
            if "," in text and "." in text:
                if text.rfind(",") > text.rfind("."):
                    text = text.replace(".", "").replace(",", ".")
                else:
                    text = text.replace(",", "")
            elif "," in text:
                text = text.replace(",", ".")
            return float(text)
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    for fmt in (
        "%Y-%m-%d",
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if val in (None, ""):
        return False
    if isinstance(val, (int, float)):
        return val != 0
    return str(val).strip().lower() in {"1", "true", "yes", "da", "neachitat", "neplatit", "unpaid", "restant"}


def _address_from_obj(obj: dict[str, Any]) -> str | None:
    addresses = obj.get("addresses")
    if isinstance(addresses, list):
        for item in addresses:
            if isinstance(item, dict):
                direct_list = _first_text(item, "address", "adresa", "full_address", "fullAddress")
                if direct_list:
                    return direct_list
    direct = _first_text(obj, "address", "adresa", "full_address", "fullAddress", "billing_address", "billingAddress")
    if direct:
        return direct
    addr_obj = obj.get("address") or obj.get("billing_address") or obj.get("location")
    src = addr_obj if isinstance(addr_obj, dict) else obj
    parts: list[str] = []
    for key in ("city", "locality", "localitate", "street", "strada", "number", "numar", "building", "bloc", "apartment", "apartament"):
        v = src.get(key)
        if v not in (None, ""):
            parts.append(str(v).strip())
    return ", ".join(parts) or None


def _deduce_invoice_status(invoice: dict[str, Any], remaining: float | None, due_date: date | None) -> str:
    status = str(_first_text(invoice, "statusName", "status_name", "payment_status", "paymentStatus", "state", "stare", "status") or "").strip().lower()
    unpaid_flag = _first_val(invoice, "unpaid", "is_unpaid", "isUnpaid", "unpaid_invoice", "unpaidInvoice", "open", "is_open", "isOpen")
    paid_flag = _first_val(invoice, "paid", "is_paid", "isPaid", "paid_invoice", "paidInvoice", "settled", "is_settled", "isSettled")

    if remaining is not None:
        if remaining > 0:
            return "overdue" if due_date and due_date < date.today() else "unpaid"
        return "paid"

    if _is_truthy(unpaid_flag):
        return "overdue" if due_date and due_date < date.today() else "unpaid"

    if any(tok in status for tok in ("unpaid", "neach", "neplat", "rest", "restant", "scadent", "scadenta")):
        return "overdue" if due_date and due_date < date.today() else "unpaid"

    if _is_truthy(paid_flag) or any(tok in status for tok in ("paid", "platit", "plătit", "achitat", "stins")):
        return "paid"

    return "unknown"


class RetimApi:
    """Async HTTP client for cp.retim.ro/api."""

    def __init__(self, session: aiohttp.ClientSession, email: str, password: str) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._token: str | None = None
        self._authenticated = False

    def _url(self, endpoint: str) -> str:
        return f"{RETIM_API_URL}{endpoint}"

    def _headers(self, *, json_body: bool = False) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": RETIM_ORIGIN,
            "Referer": f"{RETIM_ORIGIN}/",
            "User-Agent": RETIM_USER_AGENT,
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        authenticated: bool = True,
        json_data: dict[str, Any] | None = None,
        retry_auth: bool = True,
    ) -> Any:
        if authenticated and not self._authenticated:
            await self.async_login()

        try:
            async with self._session.request(
                method,
                self._url(endpoint),
                headers=self._headers(json_body=json_data is not None),
                json=json_data,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 403, 419):
                    if authenticated and retry_auth:
                        self._authenticated = False
                        self._token = None
                        await self.async_login()
                        return await self._request(
                            method,
                            endpoint,
                            authenticated=authenticated,
                            json_data=json_data,
                            retry_auth=False,
                        )
                    raise RetimAuthError(f"RETIM auth failed on {endpoint}: HTTP {resp.status}")
                if resp.status >= 400:
                    raise RetimApiError(f"RETIM HTTP {resp.status} on {endpoint}: {text[:400]}")
                if not text.strip():
                    return {}
                try:
                    return await resp.json(content_type=None)
                except Exception as err:
                    raise RetimResponseError(f"Invalid RETIM JSON on {endpoint}: {text[:300]}") from err
        except RetimApiError:
            raise
        except aiohttp.ClientError as err:
            raise RetimConnectionError(f"RETIM connection error on {endpoint}: {err}") from err
        except TimeoutError as err:
            raise RetimConnectionError(f"RETIM timeout on {endpoint}") from err

    async def async_login(self) -> dict[str, Any]:
        resp = await self._request(
            "POST",
            ENDPOINT_LOGIN,
            authenticated=False,
            json_data={"email": self._email, "password": self._password},
        )
        if not isinstance(resp, dict):
            raise RetimAuthError("RETIM login returned invalid payload")

        token = _first_text(resp, "token", "access_token", "accessToken", "jwt", "plainTextToken", "auth_token", deep=True)
        if token:
            self._token = token

        msg = str(_first_text(resp, "message", "error", "status", deep=True) or "").lower()
        success = resp.get("success", resp.get("status"))
        if success is False or any(w in msg for w in ("invalid", "wrong", "incorrect", "eroare", "parol")):
            raise RetimAuthError("RETIM credentials were rejected")

        self._authenticated = True
        return resp

    async def async_validate_credentials(self) -> dict[str, Any]:
        await self.async_login()
        user = await self._request("GET", ENDPOINT_USER)
        customers = _extract_list(await self._request("GET", ENDPOINT_CUSTOMERS))
        return {
            "user": user if isinstance(user, dict) else {},
            "customers": customers,
        }

    async def async_get_all_data(self) -> dict[str, Any]:
        if not self._authenticated:
            await self.async_login()
        try:
            await self._request("POST", ENDPOINT_CUSTOMER_SYNC, json_data={})
        except RetimApiError:
            _LOGGER.debug("RETIM customer sync skipped", exc_info=True)

        user = await self._request("GET", ENDPOINT_USER)
        customers = _extract_list(await self._request("GET", ENDPOINT_CUSTOMERS))
        invoices = _extract_list(await self._request("GET", ENDPOINT_INVOICES))

        payments: list[dict[str, Any]] = []
        for ep in (ENDPOINT_PAYMENTS, ENDPOINT_CARD_PAYMENTS):
            try:
                payments.extend(_extract_list(await self._request("GET", ep)))
            except RetimApiError:
                _LOGGER.debug("RETIM optional endpoint %s unavailable", ep)

        return {
            "user": user if isinstance(user, dict) else {},
            "customers": customers,
            "invoices": invoices,
            "payments": payments,
        }


class RetimProviderClient(BaseProviderClient):
    """Provider connector for RETIM Ecologic Service."""

    provider_key = PROVIDER_RETIM
    display_name = "RETIM"

    def __init__(self, *, session: Any, username: str, password: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(session=session, username=username, password=password, options=options)
        self.api = RetimApi(session=session, email=username, password=password)

    async def async_validate(self) -> str:
        try:
            result = await self.api.async_validate_credentials()
        except RetimAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except RetimConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except (RetimResponseError, RetimApiError) as err:
            raise RoBillsParseError(str(err)) from err

        customers = result.get("customers") or []
        user = result.get("user") or {}
        first = customers[0] if customers else {}
        uid = _first_text(first, "custAccount", "customer_code", "cod_client", "id", "customer_id", "customerId") or _first_text(user, "id", "email", deep=True)
        return str(uid or self.username)

    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        try:
            raw = await self.api.async_get_all_data()
        except RetimAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except RetimConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except (RetimResponseError, RetimApiError) as err:
            raise RoBillsParseError(str(err)) from err

        profile = get_default_payment_profile(PROVIDER_RETIM)
        accounts = self._map_accounts(raw)
        bills = self._map_bills(raw, accounts, profile.payment_url, profile.beneficiary)

        # Update per-account totals
        for acc in accounts:
            acc_bills = [b for b in bills if b.account_id == acc.account_id]
            unpaid = [b for b in acc_bills if b.effective_status() in {"unpaid", "overdue"}]
            acc.unpaid_count = len(unpaid)
            acc.balance = round(sum(b.effective_remaining() for b in unpaid), 2)
            due_dates = [b.due_date for b in unpaid if b.due_date is not None]
            acc.next_due_date = min(due_dates) if due_dates else None

        total_due = round(sum(b.effective_remaining() for b in bills if b.effective_status() in {"unpaid", "overdue"}), 2)
        metrics = [
            MetricReading(key="balance_due", value=total_due, unit="RON"),
            MetricReading(key="invoices_count", value=len(bills), unit="buc"),
            MetricReading(key="payments_count", value=len(raw.get("payments") or []), unit="buc"),
        ]

        return ProviderSnapshot(
            provider=self.provider_key,
            provider_name=self.display_name,
            accounts=accounts,
            bills=bills,
            metrics=metrics,
            fetched_at=datetime.now(tz=UTC).isoformat(),
        )

    def _map_accounts(self, raw: dict[str, Any]) -> list[AccountSnapshot]:
        accounts: list[AccountSnapshot] = []
        seen: set[str] = set()
        for customer in raw.get("customers") or []:
            if not isinstance(customer, dict):
                continue
            acc_id = _first_text(
                customer,
                "custAccount",
                "customer_code",
                "cod_client",
                "id",
                "customer_id",
                "customerId",
                "client_id",
                "clientId",
                "contract_id",
                "contractId",
            )
            if not acc_id or acc_id in seen:
                continue
            seen.add(acc_id)
            name = _first_text(customer, "name", "full_name", "display_name", "customer_name", "client_name", "denumire")
            accounts.append(
                AccountSnapshot(
                    account_id=acc_id,
                    label=name or f"RETIM {acc_id}",
                    provider=self.provider_key,
                    provider_name=self.display_name,
                    contract_id=_first_text(customer, "contract_id", "contractId", "contract_number", "contractNumber"),
                    address=_address_from_obj(customer),
                    status=_first_text(customer, "status", "state", "active"),
                    category="waste",
                    extra=dict(customer),
                )
            )
        if not accounts:
            user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
            acc_id = _first_text(user, "id", "email", deep=True) or self.username
            accounts.append(
                AccountSnapshot(
                    account_id=str(acc_id),
                    label=_first_text(user, "name", "email", deep=True) or self.username,
                    provider=self.provider_key,
                    provider_name=self.display_name,
                    category="waste",
                )
            )
        return accounts

    def _match_account(self, inv: dict[str, Any], accounts: list[AccountSnapshot]) -> AccountSnapshot | None:
        candidates = {
            str(_first_val(inv, k) or "").strip()
            for k in (
                "custAccount",
                "customer_id",
                "customerId",
                "client_id",
                "clientId",
                "customer_code",
                "cod_client",
                "contract_id",
                "contractId",
                "contract_number",
                "contractNumber",
            )
        }
        candidates.discard("")
        for acc in accounts:
            acc_vals = {acc.account_id, acc.contract_id or ""}
            for k in ("id", "custAccount", "customer_id", "customerId", "code", "customer_code", "cod_client", "contract_id", "contractId"):
                v = acc.extra.get(k)
                if v not in (None, ""):
                    acc_vals.add(str(v).strip())
            if candidates & acc_vals:
                return acc
        return accounts[0] if accounts else None

    def _map_bills(
        self,
        raw: dict[str, Any],
        accounts: list[AccountSnapshot],
        default_payment_url: str | None,
        default_beneficiary: str | None,
    ) -> list[BillRecord]:
        bills: list[BillRecord] = []
        for inv in raw.get("invoices") or []:
            if not isinstance(inv, dict):
                continue
            inv_id = _first_text(
                inv,
                "invoice_number",
                "invoiceNumber",
                "number",
                "document_number",
                "documentNumber",
                "series",
                "serie",
                "id",
                "invoice_id",
                "invoiceId",
            )
            if not inv_id:
                continue
            acc = self._match_account(inv, accounts)
            account_id = acc.account_id if acc else self.username
            account_label = acc.label if acc else self.username
            amount = _safe_float(_first_val(inv, "total", "amount", "value", "invoice_value", "invoiceValue", "total_amount", "totalAmount", "valoare"))
            remaining = _safe_float(_first_val(inv, "dueAmount", "due_amount", "remaining", "amount_remaining", "amountRemaining", "rest", "rest_plata", "unpaid_amount", "unpaidAmount", "amount_to_pay", "amountToPay"))
            issue_date = _safe_date(_first_val(inv, "issue_date", "issueDate", "issued_at", "issuedAt", "invoice_date", "invoiceDate", "date", "created_at", "createdAt"))
            due_date = _safe_date(_first_val(inv, "due_date", "dueDate", "deadline", "scadenta", "payment_deadline", "paymentDeadline"))
            status = _deduce_invoice_status(inv, remaining, due_date)
            if remaining is None:
                remaining = amount if status in {"unpaid", "overdue"} else (0.0 if status == "paid" else None)

            direct_pdf = _first_text(inv, "pdf_url", "download_url", "document_url", "pdf", "url")
            pdf_url = urljoin(RETIM_BASE_URL, direct_pdf) if direct_pdf else f"{RETIM_BASE_URL}/invoices/{inv_id}/download"
            title = _first_text(inv, "title", "description", "name") or f"Factură RETIM {inv_id}"

            bills.append(
                BillRecord(
                    bill_key=f"{PROVIDER_RETIM}:{account_id}:{inv_id}",
                    provider=PROVIDER_RETIM,
                    provider_name=self.display_name,
                    account_id=account_id,
                    account_label=account_label,
                    contract_id=_first_text(inv, "contract_id", "contractId", "contract_number", "contractNumber") or (acc.contract_id if acc else None),
                    invoice_id=inv_id,
                    title=title,
                    amount=amount,
                    remaining_amount=remaining,
                    currency=(_first_text(inv, "currency", "moneda") or "RON").upper(),
                    issue_date=issue_date,
                    due_date=due_date,
                    status=status,
                    category="waste",
                    pdf_url=pdf_url,
                    payment_url=default_payment_url,
                    beneficiary=default_beneficiary,
                    source="api",
                    extra={"raw_status": _first_text(inv, "statusName", "status_name", "status")},
                )
            )
        bills.sort(key=lambda b: b.issue_date or date.min, reverse=True)
        return bills
