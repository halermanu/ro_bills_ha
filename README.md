# RO Bills — Unified Local Romanian Bills & Policies for Home Assistant

**RO Bills** (`ro_bills`) is a 100% local, open-source, HACS-ready Home Assistant custom integration that centralizes your Romanian utility bills, telecom accounts, waste collection, and insurance policies in Home Assistant, with GUI configuration, local ledger persistence, and safe payment handoff (provider payment portals, optional Pago shortcut, bank-transfer QR codes, and local payment reconciliation).

---

## Supported Providers

| Provider | Integration Mode | Capabilities |
|---|---|---|
| **Hidroelectrica** | Direct API (`ihidro.ro`) | Accounts, current/historical bills, balance allocation, monthly kWh, meter index (`1.8.0` & prosumer `1.8.0_P`), reading window status, GUI self-meter reading submission |
| **Orange România** | Direct API (`orange.ro` OAuth2) | Subscribers, current/historical invoices, shared balance reconciliation, next bill date |
| **Digi România** | Direct Web + Interactive 2FA (`digi.ro`) | SMS/Email 2FA in HA GUI, multi-address selection, saved session cookies, current & archived invoices, PDF links |
| **RETIM** | Direct API (`cp.retim.ro`) | Customer accounts, waste invoices, due amounts, payment counts, PDF links |
| **Vodafone România** | Email & PDF Collector (IMAP) | Invoice number, client code, amount, due date, IBAN, payment portal link, payment confirmation auto-reconciliation |
| **NN Asigurări / Pensii** | Email & PDF Collector (IMAP) | Policy/contract ID, insurance/pension premium amount, due date, IBAN, payment confirmation auto-reconciliation |
| **Allianz-Țiriac** | Email & PDF Collector (IMAP) | Policy/installment ID, RCA/CASCO/Home/Health tag, RON/EUR amount, due date, IBAN, payment confirmation auto-reconciliation |
| **Manual / Custom Bills** | GUI Modal / HA Service | Add any other bill or policy locally from the Lovelace dashboard |

---

## Installation on HAOS

### Option 1 — HACS (Recommended)

1. Open **HACS** → **Integrations** → `⋮` (top-right) → **Custom repositories**.
2. Add `https://github.com/halermanu/ro_bills_ha` with category **Integration**.
3. Install **RO Bills** and restart Home Assistant.

### Option 2 — Manual Copy

1. Copy `custom_components/ro_bills/` into your HAOS `/config/custom_components/ro_bills/` directory.
2. Restart Home Assistant.

---

## Adding & Configuring Accounts (100% GUI)

1. Go to **Settings → Devices & Services → Add Integration → RO Bills**.
2. First, add **RO Bills Hub** to enable unified totals (`sensor.ro_bills_hub_total_unpaid`, `sensor.ro_bills_hub_unpaid_bills_count`, `sensor.ro_bills_hub_next_due_date`), due-date reminders, and the optional Pago shortcut.
3. Add each direct provider (**Hidroelectrica**, **Orange**, **Digi**, **RETIM**):
   - **Digi** will guide you through interactive SMS/Email 2FA and address selection inside the HA UI and persist session cookies automatically.
   - **Hidroelectrica** exposes a `Meter Reading Input` (`number`) and `Submit Meter Reading` (`button`) when your self-reading window is open.
4. Add **Email Invoice Collector (IMAP)** for **Vodafone**, **NN**, and **Allianz-Țiriac**:
   - Select the **Gmail** (or Outlook/Yahoo/Custom) preset.
   - For **Gmail**, enable 2FA on your Google Account and generate an **App Password** (`Google Account → Security → App passwords`) instead of using your main password.
   - Select which providers to parse (`Vodafone România`, `NN Asigurări / Pensii`, `Allianz-Țiriac`, etc.) and set lookback window (default 90 days).
5. Use **Configure** (Options Flow) on any integration entry at any time via the GUI to adjust polling intervals, update passwords, configure a default **IBAN**, **Beneficiary**, or **Payment Portal URL**, or customize notification settings.

---

## Adding the Lovelace Dashboard Card (GUI)

The integration automatically serves `/ro_bills/ro-bills-card.js`.

1. Go to **Settings → Dashboards → `⋮` → Resources → Add Resource**:
   - **URL:** `/ro_bills/ro-bills-card.js`
   - **Resource type:** `JavaScript Module`
2. Open any dashboard → **Edit Dashboard → Add Card → Search `RO Bills Dashboard Card`** (or add `type: custom:ro-bills-card`).
3. Click **Edit** on the card to use the built-in visual card editor (`title`, `default_filter`, `group_by`, `show_paid`).

---

## Safe Pay Bill Workflow

Automated card payments in Romania require PSD2 / 3DS2 Strong Customer Authentication, so **RO Bills** never stores card numbers. Instead, clicking **Pay** on any bill opens the **Pay Bill Modal**:

- **IBAN, Beneficiary, Amount, and Payment Reference** with 1-click Copy buttons.
- **Scannable Bank-Transfer QR Code** generated locally (EPC069-12 SEPA QR for `EUR` invoices; structured Romanian transfer QR for `RON` invoices) whenever an IBAN is extracted from the email/PDF or configured in the provider's payment profile.
- **Open Provider Portal** button (direct link to Orange, Vodafone, Digi, RETIM, Hidroelectrica, NN, or Allianz-Țiriac online payment).
- **Optional Open Pago** button (`https://pago.ro`, toggleable in Hub options).
- **Inline IBAN / Payment Profile Editor** and **Mark Paid** button to update your local Home Assistant ledger immediately (auto-reconciled once the upstream provider/email confirms payment).

---

## Running Unit Tests Locally

```powershell
python -m unittest discover -s tests -v
```

---

## License & Attribution

Published under the [MIT License](LICENSE).  
Portions of the direct provider HTTP clients (Orange, Digi, RETIM, Hidroelectrica) are derived from open-source MIT-licensed Home Assistant integrations by Cristian Necrea and Marius Onițiu (`HAForgeLabs/utilitati_romania`).
