"""Mocked async tests for RETIM, Orange, Hidroelectrica, and Digi connectors."""

from __future__ import annotations

from datetime import date
import sys
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from custom_components.ro_bills.models import BillRecord
from custom_components.ro_bills.providers.digi import DigiApiClient, DigiProviderClient
from custom_components.ro_bills.providers.hidroelectrica import (
    HidroelectricaProviderClient,
    _is_encrypted_invoice_id,
    allocate_hidro_balance,
    build_usage_entity,
)
from custom_components.ro_bills.providers.orange import OrangeProviderClient
from custom_components.ro_bills.providers.retim import RetimProviderClient


class _DummySession:
    connector = object()
    timeout = None


class TestDirectProviders(unittest.IsolatedAsyncioTestCase):
    async def test_retim_snapshot_mapping(self) -> None:
        client = RetimProviderClient(session=_DummySession(), username="u@example.com", password="secret")
        mock_data = {
            "user": {"id": 1, "email": "u@example.com"},
            "customers": [
                {"id": "100", "custAccount": "RT9988", "name": "Casa", "city": "Timisoara", "street": "Str. Unirii", "number": "5"}
            ],
            "invoices": [
                {
                    "invoiceNumber": "RT-2026-01",
                    "customer_code": "RT9988",
                    "total": "42,50 LEI",
                    "dueAmount": "42.50",
                    "issueDate": "2026-12-01",
                    "dueDate": "2026-12-28",
                    "status": "neplatita",
                }
            ],
            "payments": [],
        }
        with patch.object(client.api, "async_get_all_data", AsyncMock(return_value=mock_data)):
            snap = await client.async_fetch_snapshot()

        self.assertEqual(snap.provider, "retim")
        self.assertEqual(len(snap.accounts), 1)
        self.assertEqual(snap.accounts[0].account_id, "RT9988")
        self.assertEqual(len(snap.bills), 1)
        self.assertEqual(snap.bills[0].amount, 42.50)
        self.assertEqual(snap.bills[0].remaining_amount, 42.50)
        self.assertEqual(snap.bills[0].due_date, date(2026, 12, 28))

    async def test_orange_shared_balance_reconciliation(self) -> None:
        client = OrangeProviderClient(session=_DummySession(), username="u@example.com", password="secret")
        mock_data = {
            "user_info": {"sub": "u1", "email": "u@example.com"},
            "subscribers": [
                {"msisdn": "0744111111", "profileId": "P1", "subscriberId": "S1", "subscriberType": "POSTPAY", "subscriptionName": "Fun 10", "status": "ACTIVE"},
                {"msisdn": "0744222222", "profileId": "P1", "subscriberId": "S2", "subscriberType": "BROADBAND", "subscriptionName": "Fibra", "status": "ACTIVE"},
            ],
            "invoice_infos": {
                "0744111111": {
                    "data": {
                        "customerNumber": "CUST1",
                        "invoiceInfo": {"lastBillIssuedAmount": 50.0, "lastBillIssueDate": "2026-12-01"},
                        "lastBill": {"reference": "OR-01", "dueDate": "2026-12-20"},
                        "balanceData": {"serviceBalanceAmount": 150.0, "totalBalanceAmount": 150.0},
                    }
                },
                "0744222222": {
                    "data": {
                        "customerNumber": "CUST1",
                        "invoiceInfo": {"lastBillIssuedAmount": 100.0, "lastBillIssueDate": "2026-12-01"},
                        "lastBill": {"reference": "OR-02", "dueDate": "2026-12-20"},
                        "balanceData": {"serviceBalanceAmount": 150.0, "totalBalanceAmount": 150.0},
                    }
                },
            },
            "invoice_history": {},
        }
        with patch.object(client.api, "async_get_all_data", AsyncMock(return_value=mock_data)):
            snap = await client.async_fetch_snapshot()

        self.assertEqual(len(snap.bills), 2)
        total_rem = round(sum(b.remaining_amount or 0 for b in snap.bills), 2)
        self.assertEqual(total_rem, 150.0)

    async def test_hidroelectrica_encrypted_id_prosumer_and_balance_allocation(self) -> None:
        self.assertTrue(_is_encrypted_invoice_id("AbCd1234EfGh5678IjKl9012MnOpQrSt=="))
        self.assertFalse(_is_encrypted_invoice_id("HE-2026-004512"))

        bills = [
            BillRecord(
                bill_key="hidroelectrica:U1:HE-1",
                provider="hidroelectrica",
                provider_name="Hidroelectrica",
                account_id="U1",
                account_label="Casa",
                invoice_id="HE-1",
                title="Factură energie",
                amount=180.0,
                remaining_amount=0.0,
                due_date=date(2026, 12, 20),
                category="electricity",
                status="paid",
            ),
            BillRecord(
                bill_key="hidroelectrica:U1:HE-0",
                provider="hidroelectrica",
                provider_name="Hidroelectrica",
                account_id="U1",
                account_label="Casa",
                invoice_id="HE-0",
                title="Factură energie veche",
                amount=100.0,
                remaining_amount=0.0,
                due_date=date(2026, 11, 20),
                category="electricity",
                status="paid",
            ),
        ]
        allocate_hidro_balance(bills, 180.0, "HE-1")
        self.assertEqual(bills[0].remaining_amount, 180.0)
        self.assertEqual(bills[0].status, "unpaid")
        self.assertEqual(bills[1].remaining_amount, 0.0)
        self.assertEqual(bills[1].status, "paid")

        usage_ent = build_usage_entity(
            {"contractAccountID": "UAN1", "accountID": "ACC1", "equipmentNo": "EQ1", "pod": "RO001"},
            new_meter_read="1234",
            new_meter_read_date="11.12.2026",
        )
        self.assertEqual(usage_ent["contractAccountID"], "UAN1")
        self.assertEqual(usage_ent["newmeterread"], "1234")
        self.assertEqual(usage_ent["NewMeterReadDate"], "11.12.2026")

        client = HidroelectricaProviderClient(session=_DummySession(), username="u@example.com", password="secret")
        with (
            patch.object(
                client.api,
                "async_fetch_accounts",
                AsyncMock(return_value=[{"contractAccountID": "UAN1", "accountNumber": "ACC1", "address": "14, Str. Mare, Timis", "pod": "POD1"}]),
            ),
            patch.object(
                client.api,
                "async_fetch_bill",
                AsyncMock(return_value={"Table": [{"invoiceNo": "HE-2026-10", "billamount": "210,50", "rembalance": "210,50", "billdate": "01.12.2026", "duedate": "31.12.2026"}]}),
            ),
            patch.object(client.api, "async_fetch_billing_history", AsyncMock(return_value={"Table": []})),
            patch.object(client.api, "async_fetch_usage", AsyncMock(return_value={"Table": [{"value": "345.6"}]})),
            patch.object(client.api, "async_fetch_window_dates", AsyncMock(return_value={"Table": [{"IsValid": True}]})),
            patch.object(
                client.api,
                "async_fetch_meter_read_history",
                AsyncMock(
                    return_value={
                        "Table": [
                            {"registerType": "1.8.0", "MRDate": "01.12.2026", "MRResult": "5400"},
                            {"registerType": "1.8.0_P", "MRDate": "01.12.2026", "MRResult": "1200"},
                        ]
                    }
                ),
            ),
        ):
            snap = await client.async_fetch_snapshot()

        self.assertEqual(len(snap.accounts), 1)
        self.assertTrue(snap.accounts[0].is_prosumer)
        self.assertTrue(snap.accounts[0].meter_reading_open)
        self.assertEqual(snap.accounts[0].balance, 210.50)
        self.assertEqual(snap.bills[0].invoice_id, "HE-2026-10")

    async def test_digi_html_parsing_dedup_and_2fa(self) -> None:
        sample_html = """
        <select>
          <option id="address-1234">Str. Memorandumului 10</option>
        </select>
        <h3>Facturi curente</h3>
        <div class="my-account-tbl-row" data-invoice-address="address-1234">
          <div class="my-account-tbl-col select check">
            <button data-invoices-id="9001">Select</button>
          </div>
          <div class="my-account-tbl-col date">01.12.2026</div>
          <div class="my-account-tbl-col description">Abonament Digi<span>20.12.2026</span></div>
          <div class="my-account-tbl-col amount">65,00 LEI</div>
        </div>
        <h3>Facturi achitate</h3>
        <div class="my-account-tbl-row" data-invoice-address="address-1234">
          <div class="my-account-tbl-col date">01.11.2026</div>
          <div class="my-account-tbl-col description">Abonament Digi<span>20.11.2026</span></div>
          <div class="my-account-tbl-col amount">65,00 LEI</div>
        </div>
        <script id="client-invoices-cfg">[{"id": 9001}, {"id": 8999}]</script>
        """
        parsed = DigiApiClient.parse_invoice_page(sample_html)
        rows = parsed["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].invoice_id, "9001")
        self.assertEqual(rows[1].invoice_id, "8999")
        self.assertEqual(rows[0].amount, 65.0)

        detail_html = """
        <div>Factura DIG26 nr. 123456 din data de 01.12.2026</div>
        <div>Total</div><div>65,00 LEI</div>
        <div>Rest</div><div>65,00 LEI</div>
        <div>Status</div><div>Neachitata</div>
        <a href="/my-account/invoices/pdf-download?id=9001">PDF</a>
        """
        detail = DigiApiClient.parse_invoice_detail_html("9001", detail_html)
        self.assertEqual(detail.invoice_number, "DIG26 123456")
        self.assertEqual(detail.total, 65.0)
        self.assertEqual(detail.rest, 65.0)
        self.assertEqual(detail.pdf_url, "https://www.digi.ro/my-account/invoices/pdf-download?id=9001")

        digi_provider = DigiProviderClient(session=_DummySession(), username="u@digi.ro", password="pw")
        with (
            patch.object(
                digi_provider.api,
                "async_fetch_invoices",
                AsyncMock(
                    return_value=[
                        {
                            "invoice_id": "9001",
                            "address_key": "address-1234",
                            "address": "Str. Memorandumului 10",
                            "issue_date": "01.12.2026",
                            "due_date": "20.12.2026",
                            "description": "Abonament Digi",
                            "amount": 65.0,
                            "rest": 65.0,
                            "status": "Neachitata",
                            "invoice_number": "DIG26 123456",
                            "pdf_url": "https://www.digi.ro/my-account/invoices/pdf-download?id=9001",
                            "services": [],
                        }
                    ]
                ),
            ),
            patch.object(digi_provider, "export_cookies", return_value=[{"key": "sid", "value": "abc", "domain": "digi.ro", "path": "/"}]),
        ):
            snap = await digi_provider.async_fetch_snapshot()
        await digi_provider.async_close()
        self.assertEqual(len(snap.bills), 1)
        self.assertEqual(snap.bills[0].remaining_amount, 65.0)


if __name__ == "__main__":
    unittest.main()
