"""Unit tests for IBAN validation, payment profiles, and QR generation."""

from __future__ import annotations

from datetime import date
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from custom_components.ro_bills.models import BillRecord, PaymentProfile
from custom_components.ro_bills.payment import (
    build_epc_qr_payload,
    enrich_bill_payment_info,
    generate_qr_svg,
    validate_iban,
)


class TestPaymentModule(unittest.TestCase):
    def test_validate_iban_mod97(self) -> None:
        self.assertEqual(validate_iban("ro49 aaaa 1b31 0075 9384 0000"), "RO49AAAA1B31007593840000")
        self.assertIsNone(validate_iban("RO49AAAA1B31007593840001"))  # bad check digit
        self.assertIsNone(validate_iban("RO49AAAA123"))  # wrong RO length
        self.assertIsNone(validate_iban(""))

    def test_epc_eur_vs_ron_qr_payload(self) -> None:
        eur_payload = build_epc_qr_payload(
            beneficiary="Allianz-Tiriac Asigurari S.A.",
            iban="RO49AAAA1B31007593840000",
            amount=150.5,
            currency="EUR",
            reference="Polita 998877",
        )
        self.assertIsNotNone(eur_payload)
        assert eur_payload is not None
        lines = eur_payload.splitlines()
        self.assertEqual(lines[0], "BCD")
        self.assertEqual(lines[1], "002")
        self.assertEqual(lines[7], "EUR150.50")

        ron_payload = build_epc_qr_payload(
            beneficiary="Vodafone Romania S.A.",
            iban="RO49AAAA1B31007593840000",
            amount=89.90,
            currency="RON",
            reference="Factura VDF123",
        )
        self.assertIsNotNone(ron_payload)
        assert ron_payload is not None
        self.assertIn("IBAN:RO49AAAA1B31007593840000", ron_payload)
        self.assertIn("AMOUNT:89.90 RON", ron_payload)
        self.assertNotIn("EUR", ron_payload)

    def test_enrich_bill_and_segno_missing_fallback(self) -> None:
        bill = BillRecord(
            bill_key="vodafone:C1:V1",
            provider="vodafone",
            provider_name="Vodafone România",
            account_id="C1",
            account_label="Vodafone C1",
            contract_id="C1",
            invoice_id="V1",
            title="Factură Vodafone V1",
            amount=75.0,
            remaining_amount=75.0,
            currency="RON",
            due_date=date(2026, 12, 25),
            status="unpaid",
        )
        profile = PaymentProfile(
            provider="vodafone",
            display_name="Vodafone România",
            category="telecom",
            payment_url="https://www.vodafone.ro/plata-online",
            iban="RO49AAAA1B31007593840000",
            beneficiary="Vodafone Romania S.A.",
        )

        with patch("custom_components.ro_bills.payment.segno", None):
            self.assertIsNone(generate_qr_svg("TEST"))
            info = enrich_bill_payment_info(bill, profile)
            self.assertEqual(info["iban"], "RO49AAAA1B31007593840000")
            self.assertEqual(info["payment_url"], "https://www.vodafone.ro/plata-online")
            self.assertIn("V1", info["payment_reference"])
            self.assertIsNotNone(info["qr_payload"])
            self.assertIsNone(info["qr_svg"])


if __name__ == "__main__":
    unittest.main()
