"""Unit tests for Romanian email & PDF parsers (Vodafone, NN, Allianz-Țiriac, custom)."""

from __future__ import annotations

from datetime import date
import sys
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from custom_components.ro_bills.providers.email_imap import reconcile_email_events
from custom_components.ro_bills.providers.email_parsers import (
    CustomEmailRule,
    EmailMessageInput,
    parse_email_message,
)


class TestEmailParsers(unittest.TestCase):
    def test_vodafone_invoice_and_payment_reconciliation(self) -> None:
        inv_msg = EmailMessageInput(
            message_id="msg-vdf-1",
            sender="facturare@vodafone.ro",
            subject="Factura Vodafone nr. VDF202612001",
            received_date=date(2026, 12, 2),
            html_body="""
            <html><body>
            <p>Bună ziua,</p>
            <p>Factura nr: VDF202612001</p>
            <p>Cod client: 55443322</p>
            <p>Data emiterii: 02.12.2026</p>
            <p>Data scadentă: 22.12.2026</p>
            <p>Total de plată: 149,90 LEI</p>
            <p>IBAN: RO49 AAAA 1B31 0075 9384 0000</p>
            <a href="https://www.vodafone.ro/plata-online?inv=VDF202612001">Plătește online</a>
            </body></html>
            """,
        )
        ev1 = parse_email_message(inv_msg)
        self.assertIsNotNone(ev1)
        assert ev1 is not None and ev1.bill is not None
        self.assertEqual(ev1.kind, "bill")
        self.assertEqual(ev1.provider, "vodafone")
        self.assertEqual(ev1.bill.invoice_id, "VDF202612001")
        self.assertEqual(ev1.bill.contract_id, "55443322")
        self.assertEqual(ev1.bill.amount, 149.90)
        self.assertEqual(ev1.bill.due_date, date(2026, 12, 22))
        self.assertEqual(ev1.bill.iban, "RO49AAAA1B31007593840000")

        conf_msg = EmailMessageInput(
            message_id="msg-vdf-2",
            sender="noreply@vodafone.ro",
            subject="Confirmare plată Vodafone",
            received_date=date(2026, 12, 5),
            text_body="Plata dumneavoastra a fost inregistrata pentru Factura nr: VDF202612001 in suma de 149,90 RON.",
        )
        ev2 = parse_email_message(conf_msg)
        self.assertIsNotNone(ev2)
        assert ev2 is not None
        self.assertEqual(ev2.kind, "payment_confirmation")

        reconciled = reconcile_email_events([ev1, ev2])
        self.assertEqual(len(reconciled), 1)
        self.assertEqual(reconciled[0].status, "paid")
        self.assertEqual(reconciled[0].remaining_amount, 0.0)

    def test_nn_insurance_email_romanian_month_date(self) -> None:
        nn_msg = EmailMessageInput(
            message_id="msg-nn-1",
            sender="notificari@nndirect.ro",
            subject="Aviz de plată poliță NN Direct",
            received_date=date(2026, 12, 1),
            text_body=(
                "Stimate client,\n"
                "Poliță nr: NN-778899\n"
                "Notă de plată: AV2026-12\n"
                "Primă de asigurare: 1.250,00 RON\n"
                "Data scadentă: 18 decembrie 2026\n"
                "Cont IBAN: RO49AAAA1B31007593840000\n"
            ),
        )
        ev = parse_email_message(nn_msg)
        self.assertIsNotNone(ev)
        assert ev is not None and ev.bill is not None
        self.assertEqual(ev.provider, "nn")
        self.assertEqual(ev.bill.contract_id, "NN-778899")
        self.assertEqual(ev.bill.invoice_id, "AV2026-12")
        self.assertEqual(ev.bill.amount, 1250.00)
        self.assertEqual(ev.bill.currency, "RON")
        self.assertEqual(ev.bill.due_date, date(2026, 12, 18))

    def test_allianz_tiriac_eur_policy_email(self) -> None:
        az_msg = EmailMessageInput(
            message_id="msg-az-1",
            sender="clienti@allianztiriac.ro",
            subject="Allianz-Țiriac: Rată scadentă poliță CASCO",
            received_date=date(2026, 12, 3),
            text_body=(
                "Polita nr: AZT-445566\n"
                "Rata nr: R2026-04\n"
                "Suma de plata: 215.40 EUR\n"
                "Termen de plata: 30.12.2026\n"
            ),
        )
        ev = parse_email_message(az_msg)
        self.assertIsNotNone(ev)
        assert ev is not None and ev.bill is not None
        self.assertEqual(ev.provider, "allianz_tiriac")
        self.assertEqual(ev.bill.contract_id, "AZT-445566")
        self.assertEqual(ev.bill.amount, 215.40)
        self.assertEqual(ev.bill.currency, "EUR")
        self.assertEqual(ev.bill.due_date, date(2026, 12, 30))
        self.assertIn("CASCO", ev.bill.title)

    def test_custom_email_rule_parser(self) -> None:
        rule = CustomEmailRule(
            provider_id="aquatim",
            display_name="Aquatim",
            sender_contains="aquatim.ro",
            category="water",
            payment_url="https://www.aquatim.ro/plata",
        )
        msg = EmailMessageInput(
            message_id="msg-aq-1",
            sender="facturi@aquatim.ro",
            subject="Factura apa nr. AQ-9001",
            received_date=date(2026, 12, 4),
            text_body="Factura nr: AQ-9001\nCod client: 112233\nTotal de plata: 64,20 LEI\nScadenta: 20/12/2026",
        )
        ev = parse_email_message(msg, custom_rules=[rule])
        self.assertIsNotNone(ev)
        assert ev is not None and ev.bill is not None
        self.assertEqual(ev.provider, "aquatim")
        self.assertEqual(ev.bill.amount, 64.20)
        self.assertEqual(ev.bill.due_date, date(2026, 12, 20))


if __name__ == "__main__":
    unittest.main()
