"""Unit tests for models and local ledger storage."""

from __future__ import annotations

from datetime import date
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from custom_components.ro_bills.models import AccountSnapshot, BillRecord, ProviderSnapshot
from custom_components.ro_bills.storage import LedgerState


class TestModelsAndStorage(unittest.TestCase):
    def test_merge_preserves_local_paid_override_until_upstream_confirms_paid(self) -> None:
        state = LedgerState()
        bill1 = BillRecord(
            bill_key="orange:0722000111:INV1",
            provider="orange",
            provider_name="Orange România",
            account_id="0722000111",
            account_label="0722000111",
            invoice_id="INV1",
            title="Factură Orange",
            amount=120.50,
            remaining_amount=120.50,
            currency="RON",
            issue_date=date(2026, 12, 1),
            due_date=date(2026, 12, 20),
            status="unpaid",
            iban="RO49AAAA1B31007593840000",
        )
        snap = ProviderSnapshot(
            provider="orange",
            provider_name="Orange România",
            accounts=[AccountSnapshot(account_id="0722000111", label="0722000111", provider="orange", provider_name="Orange România")],
            bills=[bill1],
        )

        new_keys = state.merge_provider_snapshot("entry_1", snap)
        self.assertEqual(new_keys, ["orange:0722000111:INV1"])

        # Mark paid locally
        state.set_bill_paid("orange:0722000111:INV1", True, payment_reference="TXN-42")
        self.assertEqual(state.bills["orange:0722000111:INV1"].effective_status(date(2026, 12, 10)), "paid")
        self.assertEqual(state.bills["orange:0722000111:INV1"].effective_remaining(), 0.0)

        # Next upstream poll still reports unpaid, without IBAN -> local paid & IBAN must survive
        bill1_repoll = BillRecord(
            bill_key="orange:0722000111:INV1",
            provider="orange",
            provider_name="Orange România",
            account_id="0722000111",
            account_label="0722000111",
            invoice_id="INV1",
            title="Factură Orange",
            amount=120.50,
            remaining_amount=120.50,
            currency="RON",
            issue_date=date(2026, 12, 1),
            due_date=date(2026, 12, 20),
            status="unpaid",
            iban=None,
        )
        new_keys2 = state.merge_provider_snapshot(
            "entry_1",
            ProviderSnapshot(provider="orange", provider_name="Orange România", bills=[bill1_repoll]),
        )
        self.assertEqual(new_keys2, [])
        merged = state.bills["orange:0722000111:INV1"]
        self.assertTrue(merged.paid_locally)
        self.assertEqual(merged.iban, "RO49AAAA1B31007593840000")
        self.assertEqual(merged.effective_status(date(2026, 12, 10)), "paid")

        # Upstream finally confirms paid -> paid_locally flag clears cleanly
        bill1_paid = BillRecord(
            bill_key="orange:0722000111:INV1",
            provider="orange",
            provider_name="Orange România",
            account_id="0722000111",
            account_label="0722000111",
            invoice_id="INV1",
            title="Factură Orange",
            amount=120.50,
            remaining_amount=0.0,
            currency="RON",
            issue_date=date(2026, 12, 1),
            due_date=date(2026, 12, 20),
            status="paid",
        )
        state.merge_provider_snapshot(
            "entry_1",
            ProviderSnapshot(provider="orange", provider_name="Orange România", bills=[bill1_paid]),
        )
        self.assertFalse(state.bills["orange:0722000111:INV1"].paid_locally)
        self.assertEqual(state.bills["orange:0722000111:INV1"].effective_status(date(2026, 12, 10)), "paid")

    def test_summary_manual_bills_and_serialization_roundtrip(self) -> None:
        state = LedgerState()
        rev_start = state.revision
        b_overdue = BillRecord(
            bill_key="retim:c1:R1",
            provider="retim",
            provider_name="RETIM",
            account_id="c1",
            account_label="Timisoara",
            invoice_id="R1",
            title="Salubritate",
            amount=55.25,
            remaining_amount=55.25,
            currency="RON",
            issue_date=date(2026, 11, 1),
            due_date=date(2026, 11, 25),
            status="unpaid",
        )
        b_manual = BillRecord(
            bill_key="manual:m1:M1",
            provider="manual",
            provider_name="Manual",
            account_id="m1",
            account_label="Manual",
            invoice_id="M1",
            title="Custom",
            amount=200.0,
            remaining_amount=200.0,
            currency="RON",
            issue_date=date(2026, 12, 5),
            due_date=date(2026, 12, 18),
            status="unpaid",
            source="manual",
        )
        state.add_manual_bill(b_overdue)
        state.add_manual_bill(b_manual)
        self.assertGreater(state.revision, rev_start)

        summary = state.get_summary(date(2026, 12, 11))
        self.assertEqual(summary["total_unpaid_ron"], 255.25)
        self.assertEqual(summary["unpaid_count"], 2)
        self.assertEqual(summary["overdue_count"], 1)
        self.assertEqual(summary["next_due_date"], "2026-11-25")

        payload = state.build_dashboard_payload(date(2026, 12, 11), enable_pago_shortcut=False)
        self.assertEqual(len(payload["bills"]), 2)
        self.assertEqual(payload["bills"][0]["effective_status"], "overdue")
        self.assertIsNone(payload["bills"][0]["payment"]["pago_url"])

        restored = LedgerState(state.to_dict())
        self.assertEqual(restored.get_summary(date(2026, 12, 11))["total_unpaid_ron"], 255.25)
        self.assertTrue(restored.delete_bill("manual:m1:M1"))
        self.assertEqual(restored.get_summary(date(2026, 12, 11))["total_unpaid_ron"], 55.25)


if __name__ == "__main__":
    unittest.main()
