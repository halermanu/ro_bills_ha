"""Orange Romania provider client and adapter.

Portions of this file are derived from open-source Home Assistant custom
integrations originally authored by Cristian Necrea and Marius Onițiu
(HAForgeLabs/utilitati_romania) and published under the MIT License.

Copyright (c) 2026 Cristian Necrea
Copyright (c) 2026 Marius Onițiu
Copyright (c) 2026 RO Bills Contributors
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import UTC, date, datetime
import logging
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

try:
    import aiohttp
except ImportError:  # pragma: no cover - optional in bare unit test envs
    aiohttp = None  # type: ignore[assignment]

from ..const import (
    CONF_ORANGE_APP_VERSION,
    CONF_ORANGE_CLIENT_ID,
    CONF_ORANGE_CLIENT_SECRET,
    PROVIDER_ORANGE,
)
from ..exceptions import RoBillsAuthError, RoBillsConnectionError, RoBillsParseError
from ..models import AccountSnapshot, BillRecord, MetricReading, ProviderSnapshot
from ..payment import get_default_payment_profile
from .base import BaseProviderClient

_LOGGER = logging.getLogger(__name__)

ORANGE_BASE_URL = "https://www.orange.ro"
ENDPOINT_TOKEN = "/accounts/token"
ENDPOINT_USER_INFO = "/accounts/v3/userInfo"
ENDPOINT_SUBSCRIBERS = "/myaccount/api/v5/subscribers"
ENDPOINT_INVOICE_INFO = "/myaccount/api/v5/invoice/{profile_id}/{msisdn}/invoiceInfo"
ENDPOINT_INVOICE_HISTORY = "/myaccount/api/v5/invoice/history"

BILLABLE_SUBSCRIBER_TYPES = {
    "POSTPAY",
    "BROADBAND",
    "FIXED_TV_LINE",
    "FIXED_LINE",
    "FIXED_INTERNET",
    "FIXED_VOICE",
}
PREPAY_SUBSCRIBER_TYPES = {"PREPAY", "PREPAID", "MOBILE_PREPAY"}

DEFAULT_CLIENT_ID = "07f501ee-3d7f-4eed-848c-658be314219c"
DEFAULT_CLIENT_SECRET = "cDlicFa9aaRETjgU9tDk6azeyUaBMAheQTfS"
DEFAULT_APP_VERSION = "10.10.11"
ORANGE_SCOPE = (
    "oauth.userinfo.extended myaccountb2c.access asyncchat.read "
    "eshopb2c.place_order eshopb2c.read_offers openid"
)
ORANGE_USER_AGENT = "myorange_android okhttp/4.12.0"


class OrangeApiError(Exception):
    """Base Orange API error."""


class OrangeAuthError(OrangeApiError):
    """Orange authentication failed."""


class OrangeConnectionError(OrangeApiError):
    """Orange connection failure."""


class OrangeResponseError(OrangeApiError):
    """Orange response parsing failure."""


@dataclass(slots=True)
class OrangeSessionData:
    """OAuth session tokens."""

    access_token: str
    refresh_token: str | None
    expires_at: int


def _text(val: Any) -> str:
    return "" if val is None else str(val).strip()


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any) -> float | None:
    if val in (None, "", "null") or isinstance(val, bool):
        return None
    try:
        return float(str(val).replace(",", ".").strip())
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
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _is_billable_subscriber(sub: dict[str, Any]) -> bool:
    sub_type = _text(sub.get("subscriberType")).upper()
    display = _text(sub.get("subscriberTypeDisplayName")).upper()
    if sub_type in PREPAY_SUBSCRIBER_TYPES or "PREPAY" in display:
        return False
    if sub_type in BILLABLE_SUBSCRIBER_TYPES:
        return True
    return bool(sub.get("profileId")) and bool(sub.get("msisdn"))


def _extract_customer_number(invoice_resp: dict[str, Any] | None) -> str:
    if not isinstance(invoice_resp, dict):
        return ""
    data = invoice_resp.get("data")
    if isinstance(data, dict):
        return _text(data.get("customerNumber"))
    return ""


def _format_address(sub: dict[str, Any]) -> str | None:
    for key in ("address", "serviceAddress", "installationAddress", "siteAddress"):
        val = sub.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            parts = [str(val[k]).strip() for k in ("city", "street", "number", "building", "apartment") if val.get(k)]
            if parts:
                return ", ".join(parts)
    return None


def _reconcile_shared_orange_balances(bills: list[BillRecord]) -> None:
    """Split profile-level shared balance across services when Orange duplicates totalBalanceAmount."""
    groups: dict[str, list[BillRecord]] = {}
    for bill in bills:
        key = bill.contract_id or bill.account_id
        groups.setdefault(key, []).append(bill)

    for group in groups.values():
        if len(group) <= 1:
            continue
        rem_vals = [b.remaining_amount for b in group if b.remaining_amount is not None]
        totals = []
        for b in group:
            bal = b.extra.get("balance_data")
            if isinstance(bal, dict):
                t = _safe_float(bal.get("totalBalanceAmount"))
                if t is not None:
                    totals.append(t)
        if (
            len(rem_vals) == len(group)
            and totals
            and all(abs(r - rem_vals[0]) <= 0.01 for r in rem_vals[1:])
            and all(abs(t - totals[0]) <= 0.01 for t in totals[1:])
        ):
            shared = rem_vals[0]
            sum_bills = sum(max(b.amount or 0.0, 0.0) for b in group)
            if shared > 0 and abs(sum_bills - shared) <= 0.05:
                for b in group:
                    b.remaining_amount = round(max(b.amount or 0.0, 0.0), 2)
                    b.status = "overdue" if b.remaining_amount > 0 and b.due_date and b.due_date < date.today() else (
                        "unpaid" if b.remaining_amount > 0 else "paid"
                    )


class OrangeApi:
    """Async OAuth2/REST client for My Orange Romania."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        app_version: str | None = None,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._client_id = client_id or DEFAULT_CLIENT_ID
        self._client_secret = client_secret or DEFAULT_CLIENT_SECRET
        self._app_version = app_version or DEFAULT_APP_VERSION
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._token_expires_at: int | None = None
        self._device_id = str(uuid5(NAMESPACE_DNS, f"ro-bills-orange-{username.lower().strip()}"))
        self._profile_session_id = uuid4().hex.upper()

    def _url(self, endpoint: str) -> str:
        return f"{ORANGE_BASE_URL}{endpoint}"

    def _basic_auth_header(self) -> str:
        raw = f"{self._client_id}:{self._client_secret}".encode()
        return "Basic " + base64.b64encode(raw).decode()

    def _token_valid(self) -> bool:
        if not self._access_token or not self._token_expires_at:
            return False
        now = int(datetime.now(tz=UTC).timestamp())
        return now < (self._token_expires_at - 90)

    def _headers(self, *, authenticated: bool) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": ORANGE_USER_AGENT,
            "X-App-Version": self._app_version,
            "X-Profile-Session-Id": self._profile_session_id,
            "X-Tracking-Id": str(uuid4()),
        }
        if authenticated:
            if not self._access_token:
                raise OrangeAuthError("Missing Orange access token")
            headers["Authorization"] = f"Bearer {self._access_token}"
        return headers

    async def _request_token(self, payload: dict[str, Any]) -> OrangeSessionData:
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Authorization": self._basic_auth_header(),
            "Content-Type": "application/json",
            "User-Agent": ORANGE_USER_AGENT,
            "X-App-Version": self._app_version,
            "X-Device-Id": self._device_id,
            "X-Device-Model": "Home Assistant",
            "X-Device-Os": "Android: 25 (7.1.2)",
        }
        try:
            async with self._session.post(
                self._url(ENDPOINT_TOKEN),
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                text = await resp.text()
                if resp.status in (400, 401, 403):
                    raise OrangeAuthError(f"Orange login failed: HTTP {resp.status}")
                if resp.status >= 400:
                    raise OrangeResponseError(f"Orange token HTTP {resp.status}: {text[:400]}")
                data = await resp.json(content_type=None)
        except OrangeApiError:
            raise
        except TimeoutError as err:
            raise OrangeConnectionError("Timeout during Orange authentication") from err
        except aiohttp.ClientError as err:
            raise OrangeConnectionError(f"Connection error during Orange auth: {err}") from err

        if not isinstance(data, dict) or not data.get("access_token"):
            raise OrangeAuthError("Orange token response missing access_token")

        access_token = str(data["access_token"]).strip()
        refresh_token = str(data.get("refresh_token") or "").strip() or None
        expires_in = _safe_int(data.get("expires_in"), 3599)
        expires_at = int(datetime.now(tz=UTC).timestamp()) + max(expires_in, 300)

        self._access_token = access_token
        self._refresh_token = refresh_token
        self._token_expires_at = expires_at
        return OrangeSessionData(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)

    async def async_login(self) -> OrangeSessionData:
        if self._refresh_token:
            try:
                return await self._request_token(
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": self._refresh_token,
                        "scope": ORANGE_SCOPE,
                    }
                )
            except OrangeAuthError:
                self._refresh_token = None

        return await self._request_token(
            {
                "access_type": "offline",
                "grant_type": "password",
                "username": self._username,
                "password": self._password,
                "scope": ORANGE_SCOPE,
            }
        )

    async def _request_json(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        if not self._token_valid():
            await self.async_login()

        headers = self._headers(authenticated=True)
        try:
            async with self._session.request(
                method,
                self._url(endpoint),
                headers=headers,
                params=params,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    if retry_auth:
                        self._access_token = None
                        await self.async_login()
                        return await self._request_json(method, endpoint, params=params, retry_auth=False)
                    raise OrangeAuthError(f"Orange auth failed on {endpoint}: HTTP {resp.status}")
                if resp.status >= 400:
                    raise OrangeResponseError(f"Orange HTTP {resp.status} on {endpoint}: {text[:400]}")
                data = await resp.json(content_type=None)
        except OrangeApiError:
            raise
        except TimeoutError as err:
            raise OrangeConnectionError(f"Orange timeout on {endpoint}") from err
        except aiohttp.ClientError as err:
            raise OrangeConnectionError(f"Orange connection error on {endpoint}: {err}") from err

        if not isinstance(data, dict):
            raise OrangeResponseError(f"Unexpected Orange response type on {endpoint}")
        return data

    async def async_validate_credentials(self) -> dict[str, Any]:
        await self.async_login()
        user_info = await self._request_json("GET", ENDPOINT_USER_INFO)
        subs_resp = await self._request_json("GET", ENDPOINT_SUBSCRIBERS)
        subs = subs_resp.get("msisdnList")
        return {
            "user_info": user_info,
            "subscribers": [s for s in subs if isinstance(s, dict)] if isinstance(subs, list) else [],
        }

    async def async_get_all_data(self) -> dict[str, Any]:
        if not self._token_valid():
            await self.async_login()
        user_info = await self._request_json("GET", ENDPOINT_USER_INFO)
        subs_resp = await self._request_json("GET", ENDPOINT_SUBSCRIBERS)
        raw_subs = subs_resp.get("msisdnList")
        subscribers = [s for s in raw_subs if isinstance(s, dict)] if isinstance(raw_subs, list) else []

        invoice_infos: dict[str, dict[str, Any]] = {}
        history_by_customer: dict[str, dict[str, Any]] = {}

        for sub in subscribers:
            if not _is_billable_subscriber(sub):
                continue
            msisdn = _text(sub.get("msisdn"))
            profile_id = _text(sub.get("profileId"))
            if not msisdn or not profile_id:
                continue
            try:
                ep = ENDPOINT_INVOICE_INFO.format(profile_id=profile_id, msisdn=msisdn)
                invoice_infos[msisdn] = await self._request_json("GET", ep)
            except OrangeApiError as err:
                _LOGGER.warning("Failed to fetch Orange invoiceInfo for %s: %s", msisdn[-4:], err)

        for sub in subscribers:
            if not _is_billable_subscriber(sub):
                continue
            msisdn = _text(sub.get("msisdn"))
            sub_id = _text(sub.get("subscriberId"))
            cust_num = _extract_customer_number(invoice_infos.get(msisdn))
            if not cust_num or not sub_id or cust_num in history_by_customer:
                continue
            try:
                history_by_customer[cust_num] = await self._request_json(
                    "GET",
                    ENDPOINT_INVOICE_HISTORY,
                    params={"customerNumber": cust_num, "subscriberId": sub_id},
                )
            except OrangeApiError as err:
                _LOGGER.debug("Failed to fetch Orange history for %s: %s", cust_num, err)

        return {
            "user_info": user_info,
            "subscribers": subscribers,
            "invoice_infos": invoice_infos,
            "invoice_history": history_by_customer,
        }


class OrangeProviderClient(BaseProviderClient):
    """Provider connector for Orange Romania."""

    provider_key = PROVIDER_ORANGE
    display_name = "Orange"

    def __init__(self, *, session: Any, username: str, password: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(session=session, username=username, password=password, options=options)
        opts = self.options
        self.api = OrangeApi(
            session=session,
            username=username,
            password=password,
            client_id=opts.get(CONF_ORANGE_CLIENT_ID) or None,
            client_secret=opts.get(CONF_ORANGE_CLIENT_SECRET) or None,
            app_version=opts.get(CONF_ORANGE_APP_VERSION) or None,
        )

    async def async_validate(self) -> str:
        try:
            res = await self.api.async_validate_credentials()
        except OrangeAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except OrangeConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except (OrangeResponseError, OrangeApiError) as err:
            raise RoBillsParseError(str(err)) from err

        user_info = res.get("user_info") or {}
        ident = _text(user_info.get("sub") or user_info.get("email") or user_info.get("username") or self.username)
        return ident or self.username

    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        try:
            raw = await self.api.async_get_all_data()
        except OrangeAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except OrangeConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except (OrangeResponseError, OrangeApiError) as err:
            raise RoBillsParseError(str(err)) from err

        profile = get_default_payment_profile(PROVIDER_ORANGE)
        accounts = self._map_accounts(raw)
        bills = self._map_bills(raw, accounts, profile.payment_url, profile.beneficiary)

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
            MetricReading(key="services_count", value=len(accounts), unit="buc"),
            MetricReading(key="invoices_count", value=len(bills), unit="buc"),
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
        for sub in raw.get("subscribers") or []:
            msisdn = _text(sub.get("msisdn"))
            if not msisdn:
                continue
            sub_name = _text(sub.get("subscriptionName"))
            label = f"{msisdn} - {sub_name}" if sub_name else msisdn
            accounts.append(
                AccountSnapshot(
                    account_id=msisdn,
                    label=label,
                    provider=self.provider_key,
                    provider_name=self.display_name,
                    contract_id=_text(sub.get("profileId")) or None,
                    address=_format_address(sub),
                    status=_text(sub.get("status")) or None,
                    category="telecom",
                    extra={"billable": _is_billable_subscriber(sub), **sub},
                )
            )
        return accounts

    def _map_bills(
        self,
        raw: dict[str, Any],
        accounts: list[AccountSnapshot],
        default_payment_url: str | None,
        default_beneficiary: str | None,
    ) -> list[BillRecord]:
        bills: list[BillRecord] = []
        acc_by_id = {acc.account_id: acc for acc in accounts}
        invoice_infos = raw.get("invoice_infos") or {}
        history_map = raw.get("invoice_history") or {}

        # Flatten history per customerNumber
        hist_by_cust: dict[str, list[dict[str, Any]]] = {}
        for cust_num, payload in history_map.items():
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                hist_by_cust[cust_num] = [item for item in payload["data"] if isinstance(item, dict)]

        seen_keys: set[tuple[str, str, str]] = set()
        today = date.today()

        for msisdn, resp in invoice_infos.items():
            if not isinstance(resp, dict):
                continue
            data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
            inv_info = data.get("invoiceInfo") if isinstance(data.get("invoiceInfo"), dict) else {}
            last_bill = data.get("lastBill") if isinstance(data.get("lastBill"), dict) else {}
            balance = data.get("balanceData") if isinstance(data.get("balanceData"), dict) else {}
            cust_num = _text(data.get("customerNumber"))

            reference = _text(last_bill.get("reference"))
            hist_items = hist_by_cust.get(cust_num, [])
            hist_match = next((h for h in hist_items if _text(h.get("reference")) == reference), hist_items[0] if hist_items else None)

            if not reference and hist_match:
                reference = _text(hist_match.get("reference"))
            if not reference:
                reference = f"orange_{msisdn}_latest"

            amount = _safe_float(inv_info.get("lastBillIssuedAmount"))
            if amount is None and hist_match:
                amount = _safe_float(hist_match.get("issuedAmount"))

            issue_date = _safe_date(inv_info.get("lastBillIssueDate"))
            if issue_date is None and hist_match:
                issue_date = _safe_date(hist_match.get("issueDate"))

            due_date = _safe_date(last_bill.get("dueDate"))
            if due_date is None and hist_match:
                due_date = _safe_date(hist_match.get("dueDate"))

            remaining = _safe_float(balance.get("serviceBalanceAmount"))
            if remaining is None and hist_match:
                remaining = _safe_float(hist_match.get("serviceBalanceAmount"))

            dedup_key = (reference, str(amount), due_date.isoformat() if due_date else "")
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            if remaining is not None and remaining > 0:
                status = "overdue" if due_date and due_date < today else "unpaid"
            elif remaining is not None and remaining <= 0:
                status = "paid"
            else:
                status = "unknown"

            acc = acc_by_id.get(msisdn)
            bills.append(
                BillRecord(
                    bill_key=f"{PROVIDER_ORANGE}:{msisdn}:{reference}",
                    provider=PROVIDER_ORANGE,
                    provider_name=self.display_name,
                    account_id=msisdn,
                    account_label=acc.label if acc else msisdn,
                    contract_id=cust_num or (acc.contract_id if acc else None),
                    invoice_id=reference,
                    title=f"Factură Orange {msisdn}",
                    amount=amount,
                    remaining_amount=remaining,
                    currency="RON",
                    issue_date=issue_date,
                    due_date=due_date,
                    status=status,
                    category="telecom",
                    payment_url=default_payment_url,
                    beneficiary=default_beneficiary,
                    source="api",
                    extra={"balance_data": balance, "customer_number": cust_num},
                )
            )

        _reconcile_shared_orange_balances(bills)
        bills.sort(key=lambda b: b.issue_date or date.min, reverse=True)
        return bills
