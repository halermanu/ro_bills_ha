"""Hidroelectrica Romania (SEW iHidro) provider client and adapter.

Portions of this file are derived from open-source Home Assistant custom
integrations originally authored by Cristian Necrea and Marius Onițiu
(HAForgeLabs/utilitati_romania) and published under the MIT License.

Copyright (c) 2024-2026 Cristian Necrea
Copyright (c) 2026 Marius Onițiu
Copyright (c) 2026 RO Bills Contributors
"""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, date, datetime
import logging
import ssl
from typing import Any

try:
    from aiohttp import ClientSession, ClientTimeout
except ImportError:  # pragma: no cover - optional in bare unit test envs
    ClientSession = Any  # type: ignore[misc, assignment]
    ClientTimeout = None  # type: ignore[misc, assignment]

from ..const import CONF_HIDRO_VERIFY_SSL, PROVIDER_HIDROELECTRICA
from ..exceptions import RoBillsAuthError, RoBillsConnectionError, RoBillsParseError
from ..models import AccountSnapshot, BillRecord, MetricReading, ProviderSnapshot
from ..payment import get_default_payment_profile
from .base import BaseProviderClient

_LOGGER = logging.getLogger(__name__)

HIDRO_API_BASE = "https://ihidro.ro"
HIDRO_TIMEOUT_SEC = 20

PRE_AUTH_HEADERS = {
    "SourceType": "0",
    "Content-Type": "application/json",
    "Host": "hidroelectrica-svc.smartcmobile.com",
    "User-Agent": "okhttp/4.9.0",
}

POST_AUTH_HEADERS = {
    "SourceType": "1",
    "Content-Type": "application/json",
    "Host": "hidroelectrica-svc.smartcmobile.com",
    "User-Agent": "okhttp/4.9.0",
}

ENDPOINT_GET_ID = "/API/UserLogin/GetId"
ENDPOINT_VALIDATE_LOGIN = "/API/UserLogin/ValidateUserLogin"
ENDPOINT_GET_USER_SETTING = "/API/UserLogin/GetUserSetting"
ENDPOINT_GET_MULTI_METER = "/Service/Usage/GetMultiMeter"
ENDPOINT_GET_USAGE = "/Service/Usage/GetUsageGeneration"
ENDPOINT_GET_WINDOW_DATES = "/Service/SelfMeterReading/GetWindowDates"
ENDPOINT_GET_WINDOW_DATES_ENC = "/Service/SelfMeterReading/GetWindowDatesENC"
ENDPOINT_GET_PODS = "/Service/SelfMeterReading/GetPods"
ENDPOINT_GET_METER_VALUE = "/Service/SelfMeterReading/GetMeterValue"
ENDPOINT_GET_PREVIOUS_METER_READ = "/Service/SelfMeterReading/GetPreviousMeterRead"
ENDPOINT_SUBMIT_SELF_METER_READ = "/Service/SelfMeterReading/SubmitSelfMeterRead"
ENDPOINT_GET_BILL = "/Service/Billing/GetBill"
ENDPOINT_GET_BILLING_HISTORY = "/Service/Billing/GetBillingHistoryList"
ENDPOINT_GET_METER_READ_HISTORY = "/Service/IndexHistory/GetMeterReadHistory"

_INSECURE_SSL_CTX: ssl.SSLContext | None = None


def _get_ssl_param(verify_ssl: bool) -> bool | ssl.SSLContext:
    """Return aiohttp ssl parameter without blocking trust-store loads when disabled."""
    if verify_ssl:
        return True
    global _INSECURE_SSL_CTX
    if _INSECURE_SSL_CTX is None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        _INSECURE_SSL_CTX = ctx
    return _INSECURE_SSL_CTX


class HidroelectricaApiError(Exception):
    """Generic Hidroelectrica API error."""


class HidroelectricaAuthError(HidroelectricaApiError):
    """Invalid credentials for Hidroelectrica."""


class HidroelectricaConnectionError(HidroelectricaApiError):
    """Network or timeout error for Hidroelectrica."""


def _parse_ro_amount(val: Any) -> float | None:
    if val in (None, "", "null") or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).replace("RON", "").replace("LEI", "").replace("lei", "").strip()
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _parse_date(val: Any) -> date | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip().rstrip("Z")
    if " " in text:
        text = text.split(" ")[0]
    for fmt in ("%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%Y%m%d", "%Y-%m-%d", "%m/%d/%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _is_encrypted_invoice_id(val: str | None) -> bool:
    if not val:
        return False
    text = str(val).strip()
    if not text:
        return False
    if text.endswith("==") or (len(text) >= 20 and any(ch in text for ch in "+/=")):
        return True
    if len(text) >= 32 and text.isalnum():
        if any(c.islower() for c in text) and any(c.isupper() for c in text) and any(c.isdigit() for c in text):
            return True
    return False


def _extract_readable_invoice_no(source: dict[str, Any]) -> str | None:
    for key in ("exbel", "invoiceNo", "InvoiceNo", "invoiceNumber", "invoicenumber", "invoiceId"):
        cand = source.get(key)
        if cand in (None, ""):
            continue
        text = str(cand).strip()
        if text and not _is_encrypted_invoice_id(text):
            return text
    return None


def _normalize_id(val: Any) -> str:
    return "".join(ch for ch in str(val or "").strip() if ch.isalnum()).lower()


def _extract_dict_list(payload: Any, candidate_keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in candidate_keys:
        val = payload.get(key)
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict)]
        if isinstance(val, dict):
            nested = _extract_dict_list(val, candidate_keys)
            if nested:
                return nested
    for val in payload.values():
        if isinstance(val, dict):
            nested = _extract_dict_list(val, candidate_keys)
            if nested:
                return nested
    return []


def _extract_reading_rows(payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    idx_keys = (
        "MRResult", "mrResult", "prevMRResult", "Index", "index", "meterRead",
        "meterread", "readValue", "ReadValue", "newmeterread", "NewMeterRead",
    )
    date_keys = ("MRDate", "mrDate", "Date", "date", "readDate", "ReadDate", "meterReadDate", "prevMRDate")

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            has_idx = any(node.get(k) not in (None, "", "null") for k in idx_keys)
            has_dt = any(node.get(k) for k in date_keys)
            if has_idx and has_dt:
                rows.append(node)
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload or {})
    return rows


def _latest_index_from_history(history_payload: dict[str, Any] | None, register_filter: str | None = None) -> float | None:
    candidates: list[tuple[date, float]] = []
    flt = str(register_filter or "").strip().lower()
    for row in _extract_reading_rows(history_payload):
        if flt:
            reg = str(row.get("registerType") or row.get("RegisterType") or row.get("registerNo") or row.get("RegisterNo") or "").strip().lower()
            if flt not in reg:
                continue
        dt = None
        for k in ("MRDate", "mrDate", "Date", "date", "readDate", "ReadDate", "meterReadDate", "prevMRDate"):
            dt = _parse_date(row.get(k))
            if dt is not None:
                break
        if dt is None:
            continue
        val = None
        for k in ("MRResult", "mrResult", "prevMRResult", "Index", "index", "meterRead", "meterread", "readValue", "ReadValue"):
            val = _parse_ro_amount(row.get(k))
            if val is not None:
                break
        if val is not None:
            candidates.append((dt, val))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][1]


def _is_reading_window_open(window_payload: dict[str, Any] | None) -> bool:
    if not isinstance(window_payload, dict):
        return False
    rows = _extract_dict_list(window_payload, ("Table", "table", "data", "Data"))
    for row in rows or [window_payload]:
        if not isinstance(row, dict):
            continue
        for k in ("IsValid", "isValid", "isAllowed", "IsAllowed", "allow", "Allow", "WindowOpen", "windowOpen"):
            val = row.get(k)
            if isinstance(val, bool) and val:
                return True
            if str(val).strip().lower() in {"1", "true", "yes", "da", "y"}:
                return True
        start_dt = _parse_date(row.get("StartDate") or row.get("startDate") or row.get("FromDate"))
        end_dt = _parse_date(row.get("EndDate") or row.get("endDate") or row.get("ToDate"))
        if start_dt and end_dt and start_dt <= date.today() <= end_dt:
            return True
    return False


def build_usage_entity(previous_read: dict[str, Any], new_meter_read: str = "", new_meter_read_date: str = "") -> dict[str, Any]:
    """Assemble UsageSelfMeterReadEntity matching SEW Hidroelectrica API keys."""
    return {
        "contractAccountID": str(previous_read.get("contractAccountID") or ""),
        "accountID": str(previous_read.get("accountID") or ""),
        "equipmentNo": str(previous_read.get("equipmentNo") or ""),
        "registerNo": str(previous_read.get("registerNo") or ""),
        "registerType": str(previous_read.get("registerType") or ""),
        "uom": str(previous_read.get("uom") or "KWH"),
        "preDecimals": str(previous_read.get("preDecimals") or ""),
        "postDecimals": str(previous_read.get("postDecimals") or ""),
        "noMROrder": str(previous_read.get("noMROrder") or ""),
        "prevMRResult": str(previous_read.get("prevMRResult") or ""),
        "prevMRDate": str(previous_read.get("prevMRDate") or ""),
        "prevMRRsn": str(previous_read.get("prevMRRsn") or ""),
        "prevMRCat": str(previous_read.get("prevMRCat") or ""),
        "serialNumber": str(previous_read.get("serialNumber") or ""),
        "pod": str(previous_read.get("pod") or ""),
        "registerCat": str(previous_read.get("registerCat") or ""),
        "distributor": str(previous_read.get("distributor") or ""),
        "meterInterval": str(previous_read.get("meterInterval") or ""),
        "supplier": str(previous_read.get("supplier") or ""),
        "distCustomer": str(previous_read.get("distCustomer") or ""),
        "distCustomerId": str(previous_read.get("distCustomerId") or ""),
        "distContract": str(previous_read.get("distContract") or ""),
        "distContractDate": str(previous_read.get("distContractDate") or ""),
        "newmeterread": new_meter_read,
        "NewMeterReadDate": new_meter_read_date,
    }


def allocate_hidro_balance(bills: list[BillRecord], total_balance: float | None, current_invoice_id: str | None = None) -> None:
    """Allocate account rembalance accurately onto recent unpaid bills."""
    if total_balance is None or total_balance <= 0:
        return
    consum_bills = [
        b for b in bills
        if b.category == "electricity"
        and b.amount is not None
        and b.amount > 0
        and "report energie produs" not in b.title.lower()
    ]
    if not consum_bills:
        return

    norm_current = _normalize_id(current_invoice_id)
    if norm_current:
        match = next((b for b in consum_bills if _normalize_id(b.invoice_id) == norm_current), None)
        if match is not None:
            for b in consum_bills:
                b.remaining_amount = 0.0
                b.status = "paid"
            rem = round(min(float(match.amount or total_balance), float(total_balance)), 2)
            match.remaining_amount = rem
            match.status = "overdue" if match.due_date and match.due_date < date.today() else "unpaid"
            return

    ordered = sorted(
        consum_bills,
        key=lambda b: (b.due_date or date.min, b.issue_date or date.min, b.invoice_id or ""),
        reverse=True,
    )
    remaining_to_cover = round(float(total_balance), 2)
    for b in ordered:
        if remaining_to_cover <= 0.01:
            b.remaining_amount = 0.0
            b.status = "paid"
            continue
        amt = float(b.amount or 0.0)
        allocated = round(min(amt, remaining_to_cover), 2)
        b.remaining_amount = allocated
        b.status = "overdue" if b.due_date and b.due_date < date.today() else "unpaid"
        remaining_to_cover = round(remaining_to_cover - allocated, 2)


class HidroelectricaApi:
    """Async SEW client for Hidroelectrica Romania (ihidro.ro)."""

    def __init__(
        self,
        session: ClientSession,
        username: str,
        password: str,
        *,
        verify_ssl: bool = False,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._verify_ssl = verify_ssl
        self._key: str | None = None
        self._token_id: str | None = None
        self._user_id: str | None = None
        self._session_token: str | None = None
        self._auth_lock = asyncio.Lock()
        self._timeout = ClientTimeout(total=HIDRO_TIMEOUT_SEC) if ClientTimeout is not None else HIDRO_TIMEOUT_SEC

    def _extract_data(self, resp: dict[str, Any], label: str) -> dict[str, Any]:
        if not isinstance(resp, dict):
            raise HidroelectricaApiError(f"{label}: invalid JSON response")
        data = resp.get("data")
        if isinstance(data, dict):
            return data
        result = resp.get("result")
        if isinstance(result, dict):
            return result
        return resp

    async def _post(self, endpoint: str, payload: dict[str, Any], headers: dict[str, str], label: str) -> dict[str, Any]:
        url = f"{HIDRO_API_BASE}{endpoint}"
        try:
            async with self._session.post(
                url,
                json=payload,
                headers=headers,
                timeout=self._timeout,
                ssl=_get_ssl_param(self._verify_ssl),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    return data if isinstance(data, dict) else {"data": data}
                if resp.status in (401, 403):
                    raise HidroelectricaAuthError(f"{label}: HTTP {resp.status}")
                text = await resp.text()
                raise HidroelectricaApiError(f"{label}: HTTP {resp.status} — {text[:300]}")
        except HidroelectricaApiError:
            raise
        except TimeoutError as err:
            raise HidroelectricaConnectionError(f"{label}: timeout") from err
        except Exception as err:
            raise HidroelectricaConnectionError(f"{label}: {err}") from err

    async def async_login(self) -> bool:
        resp_id = await self._post(ENDPOINT_GET_ID, {}, dict(PRE_AUTH_HEADERS), "GetId")
        data_id = self._extract_data(resp_id, "GetId")
        self._key = data_id.get("key")
        self._token_id = data_id.get("tokenId")
        if not self._key or not self._token_id:
            raise HidroelectricaApiError("GetId missing key/tokenId")

        basic_pre = base64.b64encode(f"{self._key}:{self._token_id}".encode()).decode()
        login_headers = {**PRE_AUTH_HEADERS, "Authorization": f"Basic {basic_pre}"}
        now_str = datetime.now().strftime("%m/%d/%Y %H:%M:%S")
        login_payload = {
            "deviceType": "MobileApp",
            "OperatingSystem": "Android",
            "UpdatedDate": now_str,
            "Deviceid": "",
            "SessionCode": "",
            "LanguageCode": "RO",
            "password": self._password,
            "UserId": self._username,
            "TFADeviceid": "",
            "OSVersion": 14,
            "TimeOffSet": "120",
            "LUpdHideShow": now_str,
            "Browser": "NA",
        }
        resp_login = await self._post(ENDPOINT_VALIDATE_LOGIN, login_payload, login_headers, "ValidateUserLogin")
        data_login = self._extract_data(resp_login, "ValidateUserLogin")
        table = data_login.get("Table") or []
        if not table:
            raise HidroelectricaAuthError("Hidroelectrica login failed (invalid credentials or locked account)")

        row = table[0]
        self._user_id = str(row.get("UserID") or "").strip()
        self._session_token = str(row.get("SessionToken") or "").strip()
        if not self._user_id or not self._session_token:
            raise HidroelectricaAuthError("Hidroelectrica login missing UserID or SessionToken")
        return True

    async def _ensure_auth(self) -> None:
        if self._session_token:
            return
        async with self._auth_lock:
            if not self._session_token:
                await self.async_login()

    def _auth_headers(self) -> dict[str, str]:
        basic = base64.b64encode(f"{self._user_id}:{self._session_token}".encode()).decode()
        return {**POST_AUTH_HEADERS, "Authorization": f"Basic {basic}"}

    async def _post_auth(self, endpoint: str, payload: dict[str, Any], label: str) -> dict[str, Any] | None:
        await self._ensure_auth()
        try:
            return await self._post(endpoint, payload, self._auth_headers(), label)
        except HidroelectricaAuthError:
            self._session_token = None
            await self.async_login()
            return await self._post(endpoint, payload, self._auth_headers(), label)

    async def async_fetch_accounts(self) -> list[dict[str, Any]]:
        await self._ensure_auth()
        resp = await self._post_auth(
            ENDPOINT_GET_MULTI_METER,
            {"UserID": self._user_id, "LanguageCode": "RO"},
            "GetMultiMeter",
        )
        accounts = _extract_dict_list(resp, ("Table", "accounts", "Accounts", "data"))
        if accounts:
            return accounts
        settings_resp = await self._post_auth(
            ENDPOINT_GET_USER_SETTING,
            {"UserID": self._user_id, "LanguageCode": "RO"},
            "GetUserSetting",
        )
        return _extract_dict_list(settings_resp, ("Table", "accounts", "Accounts", "data"))

    async def async_fetch_bill(self, utility_account_number: str, account_number: str) -> dict[str, Any] | None:
        return await self._post_auth(
            ENDPOINT_GET_BILL,
            {
                "LanguageCode": "RO",
                "UserID": self._user_id,
                "IsBillPDF": "0",
                "UtilityAccountNumber": utility_account_number,
                "AccountNumber": account_number,
            },
            f"GetBill({utility_account_number})",
        )

    async def async_fetch_billing_history(self, utility_account_number: str, account_number: str) -> dict[str, Any] | None:
        return await self._post_auth(
            ENDPOINT_GET_BILLING_HISTORY,
            {
                "LanguageCode": "RO",
                "UserID": self._user_id,
                "UtilityAccountNumber": utility_account_number,
                "AccountNumber": account_number,
                "FromDate": "",
                "ToDate": "",
            },
            f"GetBillingHistory({utility_account_number})",
        )

    async def async_fetch_usage(self, utility_account_number: str, account_number: str) -> dict[str, Any] | None:
        return await self._post_auth(
            ENDPOINT_GET_USAGE,
            {
                "date": "",
                "IsCSR": False,
                "IsUSD": False,
                "Mode": "M",
                "HourlyType": "H",
                "UsageType": "e",
                "UsageOrGeneration": False,
                "GroupId": 0,
                "LanguageCode": "RO",
                "Type": "D",
                "MeterNumber": "",
                "IsEnterpriseUser": False,
                "SeasonType": 0,
                "DateFromDaily": "",
                "IsNetUsage": False,
                "TimeOffset": "120",
                "UserType": "Residential",
                "DateToDaily": "",
                "UtilityId": 0,
                "IsLastTendays": False,
                "UserID": self._user_id,
                "UtilityAccountNumber": utility_account_number,
                "AccountNumber": account_number,
            },
            f"GetUsage({utility_account_number})",
        )

    async def async_fetch_window_dates(self, utility_account_number: str, account_number: str) -> dict[str, Any] | None:
        return await self._post_auth(
            ENDPOINT_GET_WINDOW_DATES,
            {"UserID": self._user_id, "UtilityAccountNumber": utility_account_number, "AccountNumber": account_number},
            f"GetWindowDates({utility_account_number})",
        )

    async def async_fetch_previous_meter_read(self, utility_account_number: str, account_number: str, pod: str = "") -> dict[str, Any] | None:
        return await self._post_auth(
            ENDPOINT_GET_PREVIOUS_METER_READ,
            {
                "UserId": self._user_id,
                "UserID": self._user_id,
                "UtilityAccountNumber": utility_account_number,
                "AccountNumber": account_number,
                "podValue": pod,
            },
            f"GetPreviousMeterRead({utility_account_number})",
        )

    async def async_fetch_meter_read_history(self, utility_account_number: str, account_number: str) -> dict[str, Any] | None:
        return await self._post_auth(
            ENDPOINT_GET_METER_READ_HISTORY,
            {"UserID": self._user_id, "UtilityAccountNumber": utility_account_number, "AccountNumber": account_number},
            f"GetMeterReadHistory({utility_account_number})",
        )

    async def async_submit_meter_reading(
        self,
        *,
        utility_account_number: str,
        account_number: str,
        pod: str,
        new_meter_read: str,
    ) -> dict[str, Any] | None:
        prev_resp = await self.async_fetch_previous_meter_read(utility_account_number, account_number, pod)
        prev_rows = _extract_dict_list(prev_resp, ("Table", "data", "UsageSelfMeterReadEntity"))
        if not prev_rows:
            raise HidroelectricaApiError("Could not obtain previous meter read metadata for submission")
        prev = prev_rows[0]
        read_date = datetime.now().strftime("%d.%m.%Y")
        usage_entity = [build_usage_entity(prev, new_meter_read=new_meter_read, new_meter_read_date=read_date)]
        installation_no = str(prev.get("equipmentNo") or prev.get("InstallationNumber") or "")
        pod_val = str(prev.get("pod") or pod or "")

        await self._post_auth(
            ENDPOINT_GET_METER_VALUE,
            {
                "UserId": self._user_id,
                "podValue": pod_val,
                "InstallationNumber": installation_no,
                "AccountNumber": account_number,
                "UsageSelfMeterReadEntity": usage_entity,
            },
            f"GetMeterValue({account_number})",
        )
        return await self._post_auth(
            ENDPOINT_SUBMIT_SELF_METER_READ,
            {
                "UserId": self._user_id,
                "podValue": pod_val,
                "InstallationNumber": installation_no,
                "AccountNumber": account_number,
                "UsageSelfMeterReadEntity": usage_entity,
            },
            f"SubmitSelfMeterRead({account_number})",
        )


class HidroelectricaProviderClient(BaseProviderClient):
    """Provider connector for Hidroelectrica Romania."""

    provider_key = PROVIDER_HIDROELECTRICA
    display_name = "Hidroelectrica"

    def __init__(self, *, session: Any, username: str, password: str, options: dict[str, Any] | None = None) -> None:
        super().__init__(session=session, username=username, password=password, options=options)
        verify_ssl = bool(self.options.get(CONF_HIDRO_VERIFY_SSL, False))
        self.api = HidroelectricaApi(session=session, username=username, password=password, verify_ssl=verify_ssl)

    async def async_validate(self) -> str:
        try:
            await self.api.async_login()
            accounts = await self.api.async_fetch_accounts()
        except HidroelectricaAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except HidroelectricaConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except HidroelectricaApiError as err:
            raise RoBillsParseError(str(err)) from err

        if accounts:
            uan = str(accounts[0].get("contractAccountID") or accounts[0].get("accountNumber") or "").strip()
            if uan:
                return uan
        return self.username

    async def async_submit_reading(self, account_id: str, value: float | int | str) -> dict[str, Any] | None:
        """Submit a self-meter reading for a Hidroelectrica account."""
        try:
            accounts = await self.api.async_fetch_accounts()
            target = next(
                (a for a in accounts if str(a.get("contractAccountID") or "").strip() == account_id),
                accounts[0] if accounts else None,
            )
            if not target:
                raise RoBillsParseError(f"Hidroelectrica account {account_id} not found")
            uan = str(target.get("contractAccountID") or account_id).strip()
            acc_no = str(target.get("accountNumber") or "").strip()
            pod = str(target.get("pod") or "").strip()
            return await self.api.async_submit_meter_reading(
                utility_account_number=uan,
                account_number=acc_no,
                pod=pod,
                new_meter_read=str(int(float(value))) if float(value).is_integer() else str(value),
            )
        except HidroelectricaAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except HidroelectricaConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except HidroelectricaApiError as err:
            raise RoBillsParseError(str(err)) from err

    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        try:
            raw_accounts = await self.api.async_fetch_accounts()
        except HidroelectricaAuthError as err:
            raise RoBillsAuthError(str(err)) from err
        except HidroelectricaConnectionError as err:
            raise RoBillsConnectionError(str(err)) from err
        except HidroelectricaApiError as err:
            raise RoBillsParseError(str(err)) from err

        profile = get_default_payment_profile(PROVIDER_HIDROELECTRICA)
        accounts: list[AccountSnapshot] = []
        bills: list[BillRecord] = []
        metrics: list[MetricReading] = []

        seen_uans: set[str] = set()
        for raw_acc in raw_accounts:
            uan = str(raw_acc.get("contractAccountID") or raw_acc.get("accountNumber") or "").strip()
            if not uan or uan in seen_uans:
                continue
            seen_uans.add(uan)
            acc_no = str(raw_acc.get("accountNumber") or uan).strip()
            address = str(raw_acc.get("address") or "").strip() or None
            pod = str(raw_acc.get("pod") or "").strip()
            label = address or f"Hidroelectrica {uan}"

            bill_resp: dict[str, Any] | None = None
            hist_resp: dict[str, Any] | None = None
            usage_resp: dict[str, Any] | None = None
            win_resp: dict[str, Any] | None = None
            read_hist_resp: dict[str, Any] | None = None

            try:
                bill_resp = await self.api.async_fetch_bill(uan, acc_no)
            except HidroelectricaApiError:
                _LOGGER.debug("GetBill failed for %s", uan, exc_info=True)
            try:
                hist_resp = await self.api.async_fetch_billing_history(uan, acc_no)
            except HidroelectricaApiError:
                _LOGGER.debug("GetBillingHistory failed for %s", uan, exc_info=True)
            try:
                usage_resp = await self.api.async_fetch_usage(uan, acc_no)
            except HidroelectricaApiError:
                _LOGGER.debug("GetUsage failed for %s", uan, exc_info=True)
            try:
                win_resp = await self.api.async_fetch_window_dates(uan, acc_no)
            except HidroelectricaApiError:
                _LOGGER.debug("GetWindowDates failed for %s", uan, exc_info=True)
            try:
                read_hist_resp = await self.api.async_fetch_meter_read_history(uan, acc_no)
            except HidroelectricaApiError:
                _LOGGER.debug("GetMeterReadHistory failed for %s", uan, exc_info=True)

            bill_rows = _extract_dict_list(bill_resp, ("Table", "data", "Data"))
            current_bill = bill_rows[0] if bill_rows else (
                bill_resp.get("data") if isinstance(bill_resp, dict) and isinstance(bill_resp.get("data"), dict) else {}
            )
            rem_balance = _parse_ro_amount(
                current_bill.get("rembalance")
                or current_bill.get("remainingAmount")
                or current_bill.get("amount_remaining")
            )
            current_inv_no = _extract_readable_invoice_no(current_bill)

            hist_rows = _extract_dict_list(hist_resp, ("Table", "data", "Data", "invoices"))
            acc_bills: list[BillRecord] = []
            for idx, row in enumerate(hist_rows):
                inv_no = _extract_readable_invoice_no(row) or f"{uan}_{idx}"
                amt = _parse_ro_amount(row.get("billamount") or row.get("amount") or row.get("total"))
                rem = _parse_ro_amount(row.get("rembalance") or row.get("remainingAmount"))
                iss_dt = _parse_date(row.get("billdate") or row.get("billDate") or row.get("invoiceDate") or row.get("date"))
                due_dt = _parse_date(row.get("duedate") or row.get("dueDate") or row.get("scadenta"))
                title = str(row.get("invoiceType") or row.get("type") or f"Factură Hidroelectrica {inv_no}").strip()
                is_prosumer_bill = "produs" in title.lower() or "inject" in title.lower()
                category = "injection" if is_prosumer_bill and (amt is None or amt <= 0) else "electricity"
                status = "paid"
                if rem is not None and rem > 0:
                    status = "overdue" if due_dt and due_dt < date.today() else "unpaid"

                acc_bills.append(
                    BillRecord(
                        bill_key=f"{PROVIDER_HIDROELECTRICA}:{uan}:{inv_no}",
                        provider=PROVIDER_HIDROELECTRICA,
                        provider_name=self.display_name,
                        account_id=uan,
                        account_label=label,
                        contract_id=acc_no,
                        invoice_id=inv_no,
                        title=title,
                        amount=amt,
                        remaining_amount=rem,
                        currency="RON",
                        issue_date=iss_dt,
                        due_date=due_dt,
                        status=status,
                        category=category,
                        payment_url=profile.payment_url,
                        beneficiary=profile.beneficiary,
                        source="api",
                        extra={"pod": pod},
                    )
                )

            if not acc_bills and current_bill:
                amt = _parse_ro_amount(current_bill.get("billamount") or current_bill.get("amount"))
                iss_dt = _parse_date(current_bill.get("billdate") or current_bill.get("billDate") or current_bill.get("invoiceDate"))
                due_dt = _parse_date(current_bill.get("duedate") or current_bill.get("dueDate"))
                inv_no = current_inv_no or f"{uan}_latest"
                if amt is not None or rem_balance is not None:
                    status = "paid"
                    if (rem_balance or 0) > 0:
                        status = "overdue" if due_dt and due_dt < date.today() else "unpaid"
                    acc_bills.append(
                        BillRecord(
                            bill_key=f"{PROVIDER_HIDROELECTRICA}:{uan}:{inv_no}",
                            provider=PROVIDER_HIDROELECTRICA,
                            provider_name=self.display_name,
                            account_id=uan,
                            account_label=label,
                            contract_id=acc_no,
                            invoice_id=inv_no,
                            title=f"Factură Hidroelectrica {inv_no}",
                            amount=amt,
                            remaining_amount=rem_balance,
                            currency="RON",
                            issue_date=iss_dt,
                            due_date=due_dt,
                            status=status,
                            category="electricity",
                            payment_url=profile.payment_url,
                            beneficiary=profile.beneficiary,
                            source="api",
                            extra={"pod": pod},
                        )
                    )

            allocate_hidro_balance(acc_bills, rem_balance, current_inv_no)
            bills.extend(acc_bills)

            idx_consumption = _latest_index_from_history(read_hist_resp, "1.8.0")
            if idx_consumption is None:
                idx_consumption = _latest_index_from_history(read_hist_resp)
            idx_injection = _latest_index_from_history(read_hist_resp, "1.8.0_P")
            is_prosumer = idx_injection is not None or any(b.category == "injection" for b in acc_bills)
            reading_open = _is_reading_window_open(win_resp)

            usage_rows = _extract_dict_list(usage_resp, ("Table", "data", "Data"))
            monthly_kwh = None
            if usage_rows:
                monthly_kwh = _parse_ro_amount(usage_rows[-1].get("value") or usage_rows[-1].get("Value"))

            unpaid_acc = [b for b in acc_bills if b.effective_status() in {"unpaid", "overdue"}]
            due_dates = [b.due_date for b in unpaid_acc if b.due_date is not None]
            bal = rem_balance if rem_balance is not None else round(sum(b.effective_remaining() for b in unpaid_acc), 2)

            accounts.append(
                AccountSnapshot(
                    account_id=uan,
                    label=label,
                    provider=self.provider_key,
                    provider_name=self.display_name,
                    contract_id=acc_no,
                    address=address,
                    category="electricity",
                    balance=round(float(bal), 2),
                    unpaid_count=len(unpaid_acc),
                    next_due_date=min(due_dates) if due_dates else None,
                    is_prosumer=is_prosumer,
                    meter_reading_open=reading_open,
                    extra={"pod": pod, "monthly_kwh": monthly_kwh, "meter_index": idx_consumption, "injected_index": idx_injection},
                )
            )

            if monthly_kwh is not None:
                metrics.append(MetricReading(key="monthly_consumption_kwh", value=round(monthly_kwh, 3), unit="kWh", account_id=uan))
            if idx_consumption is not None:
                metrics.append(MetricReading(key="meter_index_kwh", value=round(idx_consumption, 3), unit="kWh", account_id=uan))
            if idx_injection is not None:
                metrics.append(MetricReading(key="injected_index_kwh", value=round(idx_injection, 3), unit="kWh", account_id=uan))
            metrics.append(MetricReading(key="meter_reading_open", value=reading_open, account_id=uan))

        total_due = round(sum(a.balance or 0.0 for a in accounts), 2)
        metrics.append(MetricReading(key="balance_due", value=total_due, unit="RON"))
        bills.sort(key=lambda b: b.issue_date or date.min, reverse=True)

        return ProviderSnapshot(
            provider=self.provider_key,
            provider_name=self.display_name,
            accounts=accounts,
            bills=bills,
            metrics=metrics,
            fetched_at=datetime.now(tz=UTC).isoformat(),
        )
