"""Local persistent bill ledger for Home Assistant (with pure-Python core)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from .const import LEDGER_STORAGE_KEY, LEDGER_STORAGE_VERSION
from .models import (
    AccountSnapshot,
    BillRecord,
    PaymentProfile,
    ProviderSnapshot,
    parse_date_iso,
)
from .payment import enrich_bill_payment_info, get_default_payment_profile, validate_iban

try:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.storage import Store
except ImportError:  # pragma: no cover - allows standalone Python unit tests
    HomeAssistant = Any  # type: ignore[misc, assignment]
    Store = None  # type: ignore[assignment]


class LedgerState:
    """In-memory bill ledger state with merge, reconciliation, and summary helpers."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        raw = data or {}
        self.bills: dict[str, BillRecord] = {
            key: BillRecord.from_dict(val)
            for key, val in (raw.get("bills") or {}).items()
            if isinstance(val, dict)
        }
        self.accounts: dict[str, AccountSnapshot] = {
            key: AccountSnapshot.from_dict(val)
            for key, val in (raw.get("accounts") or {}).items()
            if isinstance(val, dict)
        }
        self.payment_profiles: dict[str, PaymentProfile] = {
            key: PaymentProfile.from_dict(val)
            for key, val in (raw.get("payment_profiles") or {}).items()
            if isinstance(val, dict)
        }
        self.notified: dict[str, list[str]] = {
            key: list(val)
            for key, val in (raw.get("notified") or {}).items()
            if isinstance(val, list)
        }
        self.entry_accounts: dict[str, list[str]] = {
            key: list(val)
            for key, val in (raw.get("entry_accounts") or {}).items()
            if isinstance(val, list)
        }
        self.last_sync_by_provider: dict[str, str] = dict(raw.get("last_sync_by_provider") or {})
        self.revision: int = int(raw.get("revision") or 1)

    def to_dict(self) -> dict[str, Any]:
        """Serialize entire ledger for HA Store persistence."""
        return {
            "bills": {k: v.to_dict() for k, v in self.bills.items()},
            "accounts": {k: v.to_dict() for k, v in self.accounts.items()},
            "payment_profiles": {k: v.to_dict() for k, v in self.payment_profiles.items()},
            "notified": {k: list(v) for k, v in self.notified.items()},
            "entry_accounts": {k: list(v) for k, v in self.entry_accounts.items()},
            "last_sync_by_provider": dict(self.last_sync_by_provider),
            "revision": self.revision,
        }

    def _bump_revision(self) -> None:
        self.revision += 1

    def get_payment_profile(self, provider: str) -> PaymentProfile:
        """Return merged payment profile (stored override over provider default)."""
        base = get_default_payment_profile(provider)
        override = self.payment_profiles.get(provider)
        if override is None:
            return base
        return PaymentProfile(
            provider=provider,
            display_name=override.display_name or base.display_name,
            category=override.category or base.category,
            payment_url=override.payment_url if override.payment_url is not None else base.payment_url,
            pago_url=override.pago_url if override.pago_url is not None else base.pago_url,
            android_package=(
                override.android_package if override.android_package is not None else base.android_package
            ),
            iban=override.iban if override.iban is not None else base.iban,
            beneficiary=override.beneficiary if override.beneficiary is not None else base.beneficiary,
            reference_template=(
                override.reference_template
                if override.reference_template is not None
                else base.reference_template
            ),
        )

    def set_payment_profile(self, provider: str, overrides: dict[str, Any]) -> PaymentProfile:
        """Update and persist custom payment profile fields for a provider."""
        current = self.get_payment_profile(provider)
        if "iban" in overrides:
            raw_iban = overrides["iban"]
            if raw_iban in (None, ""):
                current.iban = None
            else:
                normalized = validate_iban(str(raw_iban))
                if not normalized:
                    raise ValueError(f"Invalid IBAN: {raw_iban}")
                current.iban = normalized
        if "beneficiary" in overrides:
            val = str(overrides["beneficiary"] or "").strip()
            current.beneficiary = val or None
        if "payment_url" in overrides:
            val = str(overrides["payment_url"] or "").strip()
            current.payment_url = val or None
        if "reference_template" in overrides:
            val = str(overrides["reference_template"] or "").strip()
            current.reference_template = val or current.reference_template
        self.payment_profiles[provider] = current
        self._bump_revision()
        return current

    def merge_provider_snapshot(
        self,
        entry_id: str,
        snapshot: ProviderSnapshot,
    ) -> list[str]:
        """Merge a freshly polled ProviderSnapshot into the local ledger.

        Returns list of newly discovered bill_keys.
        """
        new_bill_keys: list[str] = []
        now_iso = snapshot.fetched_at or datetime.now(tz=UTC).isoformat()

        # Replace accounts belonging to this config entry
        previous_acc_keys = set(self.entry_accounts.get(entry_id, []))
        current_acc_keys: list[str] = []
        for acc in snapshot.accounts:
            acc_key = f"{entry_id}:{acc.provider}:{acc.account_id}"
            self.accounts[acc_key] = acc
            current_acc_keys.append(acc_key)
        for stale_key in previous_acc_keys - set(current_acc_keys):
            self.accounts.pop(stale_key, None)
        self.entry_accounts[entry_id] = current_acc_keys

        # Merge bills while preserving local payment state and richer fields
        for incoming in snapshot.bills:
            existing = self.bills.get(incoming.bill_key)
            if existing is None:
                self.bills[incoming.bill_key] = BillRecord.from_dict(incoming.to_dict())
                new_bill_keys.append(incoming.bill_key)
                continue

            # Preserve rich fields if a later poll omits them
            merged = BillRecord.from_dict(incoming.to_dict())
            if not merged.pdf_url and existing.pdf_url:
                merged.pdf_url = existing.pdf_url
            if not merged.payment_url and existing.payment_url:
                merged.payment_url = existing.payment_url
            if not merged.iban and existing.iban:
                merged.iban = existing.iban
            if not merged.beneficiary and existing.beneficiary:
                merged.beneficiary = existing.beneficiary
            if not merged.payment_reference and existing.payment_reference:
                merged.payment_reference = existing.payment_reference
            if merged.amount is None and existing.amount is not None:
                merged.amount = existing.amount
            if merged.due_date is None and existing.due_date is not None:
                merged.due_date = existing.due_date
            if merged.issue_date is None and existing.issue_date is not None:
                merged.issue_date = existing.issue_date

            # Reconcile local paid override against upstream status
            if merged.status == "paid":
                merged.paid_locally = False
                if not merged.paid_at:
                    merged.paid_at = existing.paid_at or now_iso
                if not merged.local_payment_ref and existing.local_payment_ref:
                    merged.local_payment_ref = existing.local_payment_ref
            elif existing.paid_locally:
                merged.paid_locally = True
                merged.paid_at = existing.paid_at
                merged.local_payment_ref = existing.local_payment_ref

            self.bills[merged.bill_key] = merged

        self.last_sync_by_provider[snapshot.provider] = now_iso
        self._bump_revision()
        return new_bill_keys

    def set_bill_paid(
        self,
        bill_key: str,
        paid: bool,
        *,
        payment_reference: str | None = None,
        paid_amount: float | None = None,
    ) -> BillRecord:
        """Mark or unmark a bill as paid locally."""
        bill = self.bills.get(bill_key)
        if bill is None:
            raise KeyError(f"Bill not found: {bill_key}")

        if paid:
            bill.paid_locally = True
            bill.paid_at = datetime.now(tz=UTC).isoformat()
            if payment_reference:
                bill.local_payment_ref = payment_reference.strip()
            if paid_amount is not None:
                bill.extra["paid_amount"] = round(float(paid_amount), 2)
        else:
            bill.paid_locally = False
            bill.paid_at = None
            bill.local_payment_ref = None
            if bill.status == "paid" and bill.source == "manual":
                bill.status = "unpaid"
                bill.remaining_amount = bill.amount

        self._bump_revision()
        return bill

    def add_manual_bill(self, bill: BillRecord) -> BillRecord:
        """Insert or update a manually created bill."""
        self.bills[bill.bill_key] = bill
        self._bump_revision()
        return bill

    def delete_bill(self, bill_key: str) -> bool:
        """Delete a bill from local ledger."""
        removed = self.bills.pop(bill_key, None) is not None
        self.notified.pop(bill_key, None)
        if removed:
            self._bump_revision()
        return removed

    def record_notified(self, bill_key: str, kind: str) -> bool:
        """Record notification if not already sent; returns True if newly recorded."""
        kinds = self.notified.setdefault(bill_key, [])
        if kind in kinds:
            return False
        kinds.append(kind)
        return True

    def get_summary(self, today: date | None = None) -> dict[str, Any]:
        """Compute aggregate balances, counts, and next due date across all bills."""
        ref_today = today or date.today()
        total_unpaid_ron = 0.0
        unpaid_count = 0
        overdue_count = 0
        paid_this_month_ron = 0.0
        due_dates: list[date] = []
        by_provider: dict[str, dict[str, Any]] = {}

        for bill in self.bills.values():
            eff_status = bill.effective_status(ref_today)
            eff_rem = bill.effective_remaining()
            currency = (bill.currency or "RON").upper()

            prov_entry = by_provider.setdefault(
                bill.provider,
                {
                    "provider": bill.provider,
                    "provider_name": bill.provider_name,
                    "unpaid_count": 0,
                    "overdue_count": 0,
                    "total_due_ron": 0.0,
                    "next_due_date": None,
                },
            )

            if eff_status in {"unpaid", "overdue"}:
                unpaid_count += 1
                prov_entry["unpaid_count"] += 1
                if eff_status == "overdue":
                    overdue_count += 1
                    prov_entry["overdue_count"] += 1
                if currency == "RON":
                    total_unpaid_ron += eff_rem
                    prov_entry["total_due_ron"] = round(prov_entry["total_due_ron"] + eff_rem, 2)
                if bill.due_date:
                    due_dates.append(bill.due_date)
                    existing_prov_due = parse_date_iso(prov_entry["next_due_date"])
                    if existing_prov_due is None or bill.due_date < existing_prov_due:
                        prov_entry["next_due_date"] = bill.due_date.isoformat()
            elif eff_status == "paid":
                paid_dt = parse_date_iso(bill.paid_at) or bill.issue_date
                if paid_dt and paid_dt.year == ref_today.year and paid_dt.month == ref_today.month:
                    if currency == "RON" and bill.amount is not None:
                        paid_this_month_ron += float(bill.amount)

        next_due = min(due_dates).isoformat() if due_dates else None
        return {
            "total_unpaid_ron": round(total_unpaid_ron, 2),
            "unpaid_count": unpaid_count,
            "overdue_count": overdue_count,
            "total_bills": len(self.bills),
            "paid_this_month_ron": round(paid_this_month_ron, 2),
            "next_due_date": next_due,
            "by_provider": by_provider,
            "revision": self.revision,
        }

    def build_dashboard_payload(
        self,
        today: date | None = None,
        *,
        enable_pago_shortcut: bool = True,
    ) -> dict[str, Any]:
        """Build full WebSocket payload consumed by the Lovelace card."""
        ref_today = today or date.today()
        summary = self.get_summary(ref_today)

        sorted_bills = sorted(
            self.bills.values(),
            key=lambda b: (
                0 if b.effective_status(ref_today) == "overdue" else (
                    1 if b.effective_status(ref_today) == "unpaid" else 2
                ),
                b.due_date or date.max,
                -(b.issue_date.toordinal() if b.issue_date else 0),
                b.bill_key,
            ),
        )

        enriched_bills: list[dict[str, Any]] = []
        for bill in sorted_bills:
            profile = self.get_payment_profile(bill.provider)
            payment_info = enrich_bill_payment_info(
                bill,
                profile,
                enable_pago_shortcut=enable_pago_shortcut,
                include_qr_svg=True,
            )
            item = bill.to_dict()
            item["effective_status"] = bill.effective_status(ref_today)
            item["effective_remaining"] = bill.effective_remaining()
            item["payment"] = payment_info
            enriched_bills.append(item)

        profiles_dict = {
            prov: self.get_payment_profile(prov).to_dict()
            for prov in sorted({b.provider for b in self.bills.values()} | set(self.payment_profiles.keys()))
        }

        return {
            "revision": self.revision,
            "summary": summary,
            "accounts": [acc.to_dict() for acc in self.accounts.values()],
            "bills": enriched_bills,
            "payment_profiles": profiles_dict,
            "last_sync_by_provider": dict(self.last_sync_by_provider),
        }


class BillsLedgerStore:
    """Home Assistant persistent Store wrapper around LedgerState."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = Store(hass, LEDGER_STORAGE_VERSION, LEDGER_STORAGE_KEY) if Store else None
        self.state = LedgerState()
        self._loaded = False

    async def async_load(self) -> LedgerState:
        """Load ledger data from `.storage/ro_bills.ledger` once."""
        if self._loaded:
            return self.state
        if self._store is not None:
            stored = await self._store.async_load()
            if isinstance(stored, dict):
                self.state = LedgerState(stored)
        self._loaded = True
        return self.state

    async def async_save(self) -> None:
        """Persist ledger state immediately."""
        if self._store is not None:
            await self._store.async_save(self.state.to_dict())

    async def async_merge_snapshot(
        self,
        entry_id: str,
        snapshot: ProviderSnapshot,
    ) -> list[str]:
        """Merge a provider snapshot and persist."""
        await self.async_load()
        new_keys = self.state.merge_provider_snapshot(entry_id, snapshot)
        await self.async_save()
        return new_keys

    async def async_set_bill_paid(
        self,
        bill_key: str,
        paid: bool,
        *,
        payment_reference: str | None = None,
        paid_amount: float | None = None,
    ) -> BillRecord:
        """Mark or unmark a bill as paid and persist."""
        await self.async_load()
        bill = self.state.set_bill_paid(
            bill_key,
            paid,
            payment_reference=payment_reference,
            paid_amount=paid_amount,
        )
        await self.async_save()
        return bill

    async def async_add_manual_bill(self, bill: BillRecord) -> BillRecord:
        """Add manual bill and persist."""
        await self.async_load()
        saved = self.state.add_manual_bill(bill)
        await self.async_save()
        return saved

    async def async_delete_bill(self, bill_key: str) -> bool:
        """Delete bill and persist."""
        await self.async_load()
        removed = self.state.delete_bill(bill_key)
        if removed:
            await self.async_save()
        return removed

    async def async_set_payment_profile(
        self,
        provider: str,
        overrides: dict[str, Any],
    ) -> PaymentProfile:
        """Update provider payment profile and persist."""
        await self.async_load()
        profile = self.state.set_payment_profile(provider, overrides)
        await self.async_save()
        return profile
