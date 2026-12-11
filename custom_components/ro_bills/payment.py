"""Payment profile defaults, IBAN validation, and QR payload/SVG generation."""

from __future__ import annotations

import re
from typing import Any

from .const import (
    PROVIDER_ALLIANZ,
    PROVIDER_CUSTOM_EMAIL,
    PROVIDER_DIGI,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_MANUAL,
    PROVIDER_NN,
    PROVIDER_ORANGE,
    PROVIDER_RETIM,
    PROVIDER_VODAFONE,
)
from .models import BillRecord, PaymentProfile

try:
    import segno
except ImportError:  # pragma: no cover - optional in bare unit test envs
    segno = None  # type: ignore[assignment]


DEFAULT_PAYMENT_PROFILES: dict[str, PaymentProfile] = {
    PROVIDER_ORANGE: PaymentProfile(
        provider=PROVIDER_ORANGE,
        display_name="Orange România",
        category="telecom",
        payment_url="https://www.orange.ro/myaccount/reshape/plata-factura-online",
        beneficiary="Orange Romania S.A.",
        reference_template="Factura {invoice_id} Cod client {contract_id}",
    ),
    PROVIDER_VODAFONE: PaymentProfile(
        provider=PROVIDER_VODAFONE,
        display_name="Vodafone România",
        category="telecom",
        payment_url="https://www.vodafone.ro/plata-online",
        beneficiary="Vodafone Romania S.A.",
        reference_template="Factura {invoice_id} Cod client {contract_id}",
    ),
    PROVIDER_DIGI: PaymentProfile(
        provider=PROVIDER_DIGI,
        display_name="Digi România",
        category="telecom",
        payment_url="https://www.digi.ro/my-account/invoices",
        beneficiary="Digi Romania S.A.",
        reference_template="Factura {invoice_id} Contract {contract_id}",
    ),
    PROVIDER_RETIM: PaymentProfile(
        provider=PROVIDER_RETIM,
        display_name="RETIM Ecologic Service",
        category="waste",
        payment_url="https://retim.ro/plata-online/",
        beneficiary="RETIM Ecologic Service S.A.",
        reference_template="Factura {invoice_id} Cod client {account_id}",
    ),
    PROVIDER_HIDROELECTRICA: PaymentProfile(
        provider=PROVIDER_HIDROELECTRICA,
        display_name="Hidroelectrica",
        category="electricity",
        payment_url="https://client.hidroelectrica.ro",
        beneficiary="S.P.E.E.H. Hidroelectrica S.A.",
        reference_template="Factura {invoice_id} Contract {contract_id}",
    ),
    PROVIDER_NN: PaymentProfile(
        provider=PROVIDER_NN,
        display_name="NN Asigurări / Pensii",
        category="insurance",
        payment_url="https://www.nndirect.ro",
        beneficiary="NN Asigurari de Viata S.A.",
        reference_template="Polita {contract_id} / {invoice_id}",
    ),
    PROVIDER_ALLIANZ: PaymentProfile(
        provider=PROVIDER_ALLIANZ,
        display_name="Allianz-Țiriac Asigurări",
        category="insurance",
        payment_url="https://www.allianztiriac.ro/ro_RO/plata-online.html",
        beneficiary="Allianz-Tiriac Asigurari S.A.",
        reference_template="Polita {contract_id} / {invoice_id}",
    ),
    PROVIDER_CUSTOM_EMAIL: PaymentProfile(
        provider=PROVIDER_CUSTOM_EMAIL,
        display_name="Custom Email Provider",
        category="other",
        payment_url=None,
        beneficiary=None,
        reference_template="Factura {invoice_id}",
    ),
    PROVIDER_MANUAL: PaymentProfile(
        provider=PROVIDER_MANUAL,
        display_name="Manual / Other Bill",
        category="other",
        payment_url=None,
        beneficiary=None,
        reference_template="{invoice_id}",
    ),
}


def validate_iban(iban: str | None) -> str | None:
    """Normalize and validate an IBAN using ISO 13616 MOD-97.

    Returns the normalized uppercase IBAN without spaces, or None if invalid.
    """
    if not iban:
        return None
    cleaned = re.sub(r"\s+", "", str(iban)).upper()
    if len(cleaned) < 15 or len(cleaned) > 34:
        return None
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]+", cleaned):
        return None
    if cleaned.startswith("RO") and len(cleaned) != 24:
        return None

    rearranged = cleaned[4:] + cleaned[:4]
    numeric = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in rearranged)
    remainder = 0
    for ch in numeric:
        remainder = (remainder * 10 + int(ch)) % 97
    return cleaned if remainder == 1 else None


def format_payment_reference(bill: BillRecord, profile: PaymentProfile | None) -> str:
    """Build a concise payment reference string for bank transfer / portal."""
    if bill.payment_reference:
        return str(bill.payment_reference).strip()[:140]

    template = (
        profile.reference_template
        if profile and profile.reference_template
        else "{invoice_id} / {contract_id}"
    )
    invoice_id = (bill.invoice_id or "").strip()
    contract_id = (bill.contract_id or bill.account_id or "").strip()
    account_id = (bill.account_id or "").strip()

    rendered = template.format(
        invoice_id=invoice_id or bill.title or bill.bill_key,
        contract_id=contract_id or invoice_id,
        account_id=account_id or contract_id,
    )
    rendered = re.sub(r"\s+", " ", rendered).strip(" /,-")
    if not rendered:
        rendered = bill.title or bill.bill_key
    return rendered[:140]


def build_epc_qr_payload(
    beneficiary: str,
    iban: str,
    amount: float | None,
    currency: str = "RON",
    reference: str = "",
) -> str | None:
    """Build a bank-transfer QR payload.

    - For EUR invoices: follows EPC069-12 (BCD v002) standard verbatim.
    - For RON (or other non-EUR) invoices: EPC069-12 strictly restricts amount
      currency to EUR, so we generate a clean structured Romanian bank-transfer
      payload (`BENEFICIARY / IBAN / AMOUNT RON / REF`) instead of emitting an
      invalid EUR header for a RON bill.
    """
    normalized_iban = validate_iban(iban)
    if not normalized_iban:
        return None

    clean_beneficiary = re.sub(r"[\r\n]+", " ", (beneficiary or "").strip())[:70]
    if not clean_beneficiary:
        clean_beneficiary = "Beneficiar"
    clean_ref = re.sub(r"[\r\n]+", " ", (reference or "").strip())[:140]
    curr = (currency or "RON").upper().strip()

    if curr == "EUR":
        amount_line = f"EUR{amount:.2f}" if amount is not None and amount > 0 else ""
        lines = [
            "BCD",
            "002",
            "1",
            "SCT",
            "",
            clean_beneficiary,
            normalized_iban,
            amount_line,
            "",
            clean_ref,
            "",
        ]
        return "\n".join(lines)

    # Structured Romanian bank transfer payload for RON / non-EUR bills
    amount_str = f"{amount:.2f} {curr}" if amount is not None and amount > 0 else ""
    parts = [
        f"BENEFICIARY:{clean_beneficiary}",
        f"IBAN:{normalized_iban}",
    ]
    if amount_str:
        parts.append(f"AMOUNT:{amount_str}")
    if clean_ref:
        parts.append(f"REF:{clean_ref}")
    return "\n".join(parts)


def generate_qr_svg(payload: str | None) -> str | None:
    """Generate an inline SVG QR code using segno if available."""
    if not payload or segno is None:
        return None
    try:
        qr = segno.make(payload, error="M")
        return qr.svg_inline(scale=4, border=2, dark="#111827", light="#ffffff")
    except Exception:  # pragma: no cover - defensive fallback
        return None


def get_default_payment_profile(provider: str) -> PaymentProfile:
    """Return a copy of the default payment profile for a provider."""
    base = DEFAULT_PAYMENT_PROFILES.get(provider)
    if base is not None:
        return PaymentProfile.from_dict(base.to_dict())
    return PaymentProfile(
        provider=provider,
        display_name=provider.replace("_", " ").title(),
        category="other",
    )


def enrich_bill_payment_info(
    bill: BillRecord,
    profile: PaymentProfile | None = None,
    *,
    enable_pago_shortcut: bool = True,
    include_qr_svg: bool = True,
) -> dict[str, Any]:
    """Combine bill-level and provider-profile payment details and QR payload."""
    effective_profile = profile or get_default_payment_profile(bill.provider)
    payment_url = bill.payment_url or effective_profile.payment_url
    iban = validate_iban(bill.iban) or validate_iban(effective_profile.iban)
    beneficiary = bill.beneficiary or effective_profile.beneficiary or bill.provider_name
    reference = format_payment_reference(bill, effective_profile)
    amount_to_pay = bill.effective_remaining()
    if amount_to_pay <= 0 and bill.amount is not None:
        amount_to_pay = float(bill.amount)

    qr_payload = (
        build_epc_qr_payload(
            beneficiary=beneficiary,
            iban=iban,
            amount=amount_to_pay if amount_to_pay > 0 else None,
            currency=bill.currency or "RON",
            reference=reference,
        )
        if iban
        else None
    )
    qr_svg = generate_qr_svg(qr_payload) if (include_qr_svg and qr_payload) else None

    return {
        "payment_url": payment_url,
        "pago_url": effective_profile.pago_url if enable_pago_shortcut else None,
        "android_package": effective_profile.android_package if enable_pago_shortcut else None,
        "iban": iban,
        "beneficiary": beneficiary,
        "payment_reference": reference,
        "qr_payload": qr_payload,
        "qr_svg": qr_svg,
        "qr_format": "epc_eur" if (qr_payload and (bill.currency or "RON").upper() == "EUR") else ("ro_transfer" if qr_payload else None),
    }
