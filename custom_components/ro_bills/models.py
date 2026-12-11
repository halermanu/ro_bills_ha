"""Data models for RO Bills."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any


def parse_date_iso(value: Any) -> date | None:
    """Parse an ISO date or date object safely."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def date_to_iso(value: date | datetime | str | None) -> str | None:
    """Serialize a date/datetime/string safely to ISO YYYY-MM-DD."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    parsed = parse_date_iso(value)
    return parsed.isoformat() if parsed else str(value)


@dataclass(slots=True)
class BillRecord:
    """Normalized bill / policy installment record stored locally in HA."""

    bill_key: str
    provider: str
    provider_name: str
    account_id: str
    account_label: str
    contract_id: str | None = None
    invoice_id: str | None = None
    title: str = ""
    amount: float | None = None
    remaining_amount: float | None = None
    currency: str = "RON"
    issue_date: date | None = None
    due_date: date | None = None
    status: str = "unpaid"  # unpaid | overdue | paid | unknown
    category: str = "utility"
    pdf_url: str | None = None
    payment_url: str | None = None
    iban: str | None = None
    beneficiary: str | None = None
    payment_reference: str | None = None
    source: str = "api"  # api | email | manual
    paid_locally: bool = False
    paid_at: str | None = None
    local_payment_ref: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def effective_remaining(self) -> float:
        """Return remaining amount taking local paid override into account."""
        if self.paid_locally or self.status == "paid":
            return 0.0
        if self.remaining_amount is not None:
            return round(max(float(self.remaining_amount), 0.0), 2)
        if self.amount is not None and self.status in {"unpaid", "overdue"}:
            return round(max(float(self.amount), 0.0), 2)
        return 0.0

    def effective_status(self, today: date | None = None) -> str:
        """Return effective status accounting for local payment and due date."""
        if self.paid_locally or self.status == "paid":
            return "paid"
        ref_today = today or date.today()
        rem = self.effective_remaining()
        if self.status in {"unpaid", "overdue"} or rem > 0:
            if self.due_date and self.due_date < ref_today:
                return "overdue"
            return "unpaid"
        return self.status or "unknown"

    def to_dict(self) -> dict[str, Any]:
        """Serialize BillRecord for JSON storage / WebSocket payloads."""
        return {
            "bill_key": self.bill_key,
            "provider": self.provider,
            "provider_name": self.provider_name,
            "account_id": self.account_id,
            "account_label": self.account_label,
            "contract_id": self.contract_id,
            "invoice_id": self.invoice_id,
            "title": self.title,
            "amount": self.amount,
            "remaining_amount": self.remaining_amount,
            "currency": self.currency,
            "issue_date": date_to_iso(self.issue_date),
            "due_date": date_to_iso(self.due_date),
            "status": self.status,
            "category": self.category,
            "pdf_url": self.pdf_url,
            "payment_url": self.payment_url,
            "iban": self.iban,
            "beneficiary": self.beneficiary,
            "payment_reference": self.payment_reference,
            "source": self.source,
            "paid_locally": self.paid_locally,
            "paid_at": self.paid_at,
            "local_payment_ref": self.local_payment_ref,
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BillRecord:
        """Deserialize BillRecord from persisted JSON dict."""
        return cls(
            bill_key=str(data.get("bill_key") or ""),
            provider=str(data.get("provider") or "manual"),
            provider_name=str(data.get("provider_name") or data.get("provider") or "Manual"),
            account_id=str(data.get("account_id") or "default"),
            account_label=str(data.get("account_label") or data.get("account_id") or "Default"),
            contract_id=data.get("contract_id"),
            invoice_id=data.get("invoice_id"),
            title=str(data.get("title") or ""),
            amount=float(data["amount"]) if data.get("amount") is not None else None,
            remaining_amount=(
                float(data["remaining_amount"]) if data.get("remaining_amount") is not None else None
            ),
            currency=str(data.get("currency") or "RON"),
            issue_date=parse_date_iso(data.get("issue_date")),
            due_date=parse_date_iso(data.get("due_date")),
            status=str(data.get("status") or "unknown"),
            category=str(data.get("category") or "utility"),
            pdf_url=data.get("pdf_url"),
            payment_url=data.get("payment_url"),
            iban=data.get("iban"),
            beneficiary=data.get("beneficiary"),
            payment_reference=data.get("payment_reference"),
            source=str(data.get("source") or "api"),
            paid_locally=bool(data.get("paid_locally", False)),
            paid_at=data.get("paid_at"),
            local_payment_ref=data.get("local_payment_ref"),
            extra=dict(data.get("extra") or {}),
        )


@dataclass(slots=True)
class AccountSnapshot:
    """Normalized provider account / consumption location snapshot."""

    account_id: str
    label: str
    provider: str
    provider_name: str
    contract_id: str | None = None
    address: str | None = None
    status: str | None = None
    category: str = "utility"
    balance: float | None = None
    unpaid_count: int = 0
    next_due_date: date | None = None
    is_prosumer: bool = False
    meter_reading_open: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize AccountSnapshot."""
        return {
            "account_id": self.account_id,
            "label": self.label,
            "provider": self.provider,
            "provider_name": self.provider_name,
            "contract_id": self.contract_id,
            "address": self.address,
            "status": self.status,
            "category": self.category,
            "balance": self.balance,
            "unpaid_count": self.unpaid_count,
            "next_due_date": date_to_iso(self.next_due_date),
            "is_prosumer": self.is_prosumer,
            "meter_reading_open": self.meter_reading_open,
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AccountSnapshot:
        """Deserialize AccountSnapshot."""
        return cls(
            account_id=str(data.get("account_id") or ""),
            label=str(data.get("label") or ""),
            provider=str(data.get("provider") or ""),
            provider_name=str(data.get("provider_name") or ""),
            contract_id=data.get("contract_id"),
            address=data.get("address"),
            status=data.get("status"),
            category=str(data.get("category") or "utility"),
            balance=float(data["balance"]) if data.get("balance") is not None else None,
            unpaid_count=int(data.get("unpaid_count") or 0),
            next_due_date=parse_date_iso(data.get("next_due_date")),
            is_prosumer=bool(data.get("is_prosumer", False)),
            meter_reading_open=bool(data.get("meter_reading_open", False)),
            extra=dict(data.get("extra") or {}),
        )


@dataclass(slots=True)
class MetricReading:
    """Supplemental provider reading or metric (e.g. kWh consumption, meter index)."""

    key: str
    value: float | int | str | None
    unit: str | None = None
    account_id: str | None = None
    period: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ProviderSnapshot:
    """Full snapshot returned by a provider connector poll."""

    provider: str
    provider_name: str
    accounts: list[AccountSnapshot] = field(default_factory=list)
    bills: list[BillRecord] = field(default_factory=list)
    metrics: list[MetricReading] = field(default_factory=list)
    fetched_at: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class PaymentProfile:
    """Payment metadata and defaults for a provider."""

    provider: str
    display_name: str
    category: str
    payment_url: str | None = None
    pago_url: str | None = "https://pago.ro"
    android_package: str | None = "ro.pagoplateste.pago"
    iban: str | None = None
    beneficiary: str | None = None
    reference_template: str | None = "{invoice_id} / {contract_id}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize PaymentProfile."""
        return {
            "provider": self.provider,
            "display_name": self.display_name,
            "category": self.category,
            "payment_url": self.payment_url,
            "pago_url": self.pago_url,
            "android_package": self.android_package,
            "iban": self.iban,
            "beneficiary": self.beneficiary,
            "reference_template": self.reference_template,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PaymentProfile:
        """Deserialize PaymentProfile."""
        return cls(
            provider=str(data.get("provider") or "manual"),
            display_name=str(data.get("display_name") or data.get("provider") or "Manual"),
            category=str(data.get("category") or "other"),
            payment_url=data.get("payment_url"),
            pago_url=data.get("pago_url", "https://pago.ro"),
            android_package=data.get("android_package", "ro.pagoplateste.pago"),
            iban=data.get("iban"),
            beneficiary=data.get("beneficiary"),
            reference_template=data.get("reference_template", "{invoice_id} / {contract_id}"),
        )
