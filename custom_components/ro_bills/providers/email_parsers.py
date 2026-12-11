"""Romanian email and PDF invoice parsers for Vodafone, NN, Allianz-Țiriac, and others."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from html import unescape
import io
import re
from typing import Any

from ..const import (
    PROVIDER_ALLIANZ,
    PROVIDER_CUSTOM_EMAIL,
    PROVIDER_DIGI,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_NN,
    PROVIDER_ORANGE,
    PROVIDER_RETIM,
    PROVIDER_VODAFONE,
)
from ..models import BillRecord
from ..payment import get_default_payment_profile, validate_iban

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - optional in bare test envs
    PdfReader = None  # type: ignore[assignment]

ROMANIAN_MONTHS = {
    "ianuarie": 1,
    "ian": 1,
    "februarie": 2,
    "feb": 2,
    "martie": 3,
    "mar": 3,
    "aprilie": 4,
    "apr": 4,
    "mai": 5,
    "iunie": 6,
    "iun": 6,
    "iulie": 7,
    "iul": 7,
    "august": 8,
    "aug": 8,
    "septembrie": 9,
    "sept": 9,
    "sep": 9,
    "octombrie": 10,
    "oct": 10,
    "noiembrie": 11,
    "nov": 11,
    "decembrie": 12,
    "dec": 12,
}

RE_HTML_TAG = re.compile(r"<[^>]+>")
RE_STYLE_SCRIPT = re.compile(r"<(?:style|script)[^>]*>.*?</(?:style|script)>", re.I | re.S)
RE_IBAN = re.compile(r"\b(RO\s*[0-9]{2}(?:\s*[A-Z0-9]){20})\b", re.I)
RE_URL = re.compile(r"https?://[^\s<>\"')]+", re.I)
RE_MONEY = re.compile(r"([0-9]{1,3}(?:[.\s][0-9]{3})*(?:,[0-9]{2})|[0-9]+(?:[.,][0-9]{2})?)\s*(RON|LEI|EUR|EURO)\b", re.I)
RE_NUM_DATE = re.compile(r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2})\b")
RE_RO_MONTH_DATE = re.compile(
    r"\b(\d{1,2})\s+(ianuarie|ian|februarie|feb|martie|mar|aprilie|apr|mai|iunie|iun|iulie|iul|august|aug|septembrie|sept|sep|octombrie|oct|noiembrie|nov|decembrie|dec)\s+(\d{4})\b",
    re.I,
)

PAYMENT_CONFIRMATION_MARKERS = (
    "plata dumneavoastra a fost inregistrata",
    "plata a fost confirmata",
    "plata a fost efectuata",
    "confirmare plata",
    "confirmarea platii",
    "multumim pentru plata",
    "tranzactie aprobata",
    "plata reusita",
    "payment received",
    "payment confirmation",
)


@dataclass(slots=True)
class EmailAttachment:
    """Extracted email attachment (typically PDF invoice)."""

    filename: str
    content_type: str
    data: bytes


@dataclass(slots=True)
class EmailMessageInput:
    """Normalized email input passed to parsers."""

    message_id: str
    sender: str
    subject: str
    received_date: date | None = None
    text_body: str = ""
    html_body: str = ""
    attachments: list[EmailAttachment] = field(default_factory=list)


@dataclass(slots=True)
class ParsedEmailEvent:
    """Result from parsing an invoice or payment confirmation email."""

    kind: str  # "bill" | "payment_confirmation"
    provider: str
    bill: BillRecord | None = None
    invoice_id: str | None = None
    contract_id: str | None = None
    paid_amount: float | None = None
    paid_date: date | None = None


@dataclass(slots=True)
class CustomEmailRule:
    """User-configurable rule for parsing arbitrary Romanian bill emails."""

    provider_id: str
    display_name: str
    sender_contains: str
    subject_contains: str = ""
    category: str = "other"
    payment_url: str | None = None
    iban: str | None = None
    beneficiary: str | None = None


def fold_diacritics(text: str) -> str:
    """Normalize Romanian diacritics to ASCII equivalents for resilient matching."""
    table = str.maketrans(
        {
            "ă": "a", "Ă": "A",
            "â": "a", "Â": "A",
            "î": "i", "Î": "I",
            "ș": "s", "Ș": "S", "ş": "s", "Ş": "S",
            "ț": "t", "Ț": "T", "ţ": "t", "Ţ": "T",
        }
    )
    return text.translate(table)


def html_to_text(html: str) -> str:
    """Convert HTML email body into normalized plain text."""
    if not html:
        return ""
    cleaned = RE_STYLE_SCRIPT.sub(" ", html)
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"</(?:p|div|tr|li|h[1-6])>", "\n", cleaned, flags=re.I)
    cleaned = RE_HTML_TAG.sub(" ", cleaned)
    cleaned = unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


def extract_pdf_text(data: bytes) -> str:
    """Extract text from PDF bytes using pypdf if available."""
    if not data or PdfReader is None:
        return ""
    try:
        reader = PdfReader(io.BytesIO(data))
        parts: list[str] = []
        for page in reader.pages[:10]:
            txt = page.extract_text() or ""
            if txt.strip():
                parts.append(txt)
        return "\n".join(parts)
    except Exception:
        return ""


def parse_ro_amount(raw: str | None) -> float | None:
    """Parse Romanian/European decimal string such as '1.234,56' or '89.50'."""
    if not raw:
        return None
    clean = re.sub(r"[^0-9,.\-]", "", str(raw).strip())
    if not clean:
        return None
    if "," in clean and "." in clean:
        if clean.rfind(",") > clean.rfind("."):
            clean = clean.replace(".", "").replace(",", ".")
        else:
            clean = clean.replace(",", "")
    elif "," in clean:
        clean = clean.replace(",", ".")
    try:
        return round(float(clean), 2)
    except ValueError:
        return None


def parse_ro_date(raw: str | None) -> date | None:
    """Parse DD.MM.YYYY, DD/MM/YYYY, YYYY-MM-DD, or Romanian month names."""
    if not raw:
        return None
    text = fold_diacritics(str(raw).strip().lower())
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        m = RE_NUM_DATE.search(text)
        if m:
            candidate = m.group(1)
            for cfmt in (fmt, "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(candidate, cfmt).date()
                except ValueError:
                    continue
            break

    m_ro = RE_RO_MONTH_DATE.search(text)
    if m_ro:
        day = int(m_ro.group(1))
        month = ROMANIAN_MONTHS.get(m_ro.group(2).lower())
        year = int(m_ro.group(3))
        if month:
            try:
                return date(year, month, day)
            except ValueError:
                return None
    return None


def _extract_iban(text: str) -> str | None:
    for m in RE_IBAN.finditer(text):
        valid = validate_iban(m.group(1))
        if valid:
            return valid
    return None


def _extract_labeled_amount(text: str, keywords: tuple[str, ...]) -> tuple[float | None, str]:
    folded = fold_diacritics(text)
    for kw in keywords:
        pattern = re.compile(
            rf"{kw}[^\n:{{}}]{{0,45}}?([0-9]{{1,3}}(?:[.\s][0-9]{{3}})*(?:,[0-9]{{2}})|[0-9]+(?:[.,][0-9]{{2}})?)\s*(RON|LEI|EUR|EURO)?",
            re.I,
        )
        m = pattern.search(folded)
        if m:
            val = parse_ro_amount(m.group(1))
            curr = (m.group(2) or "RON").upper()
            if curr in {"LEI", "RON"}:
                curr = "RON"
            elif curr in {"EUR", "EURO"}:
                curr = "EUR"
            if val is not None and val > 0:
                return val, curr
    for m in RE_MONEY.finditer(folded):
        val = parse_ro_amount(m.group(1))
        curr = "EUR" if m.group(2).upper().startswith("EUR") else "RON"
        if val is not None and val > 0:
            return val, curr
    return None, "RON"


def _extract_labeled_date(text: str, keywords: tuple[str, ...]) -> date | None:
    folded = fold_diacritics(text)
    for kw in keywords:
        pattern = re.compile(
            rf"{kw}[^\n]{{0,40}}?(\d{{1,2}}[./-]\d{{1,2}}[./-]\d{{4}}|\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}\s+(?:ianuarie|ian|februarie|feb|martie|mar|aprilie|apr|mai|iunie|iun|iulie|iul|august|aug|septembrie|sept|sep|octombrie|oct|noiembrie|nov|decembrie|dec)\s+\d{{4}})",
            re.I,
        )
        m = pattern.search(folded)
        if m:
            dt = parse_ro_date(m.group(1))
            if dt:
                return dt
    return None


def _extract_labeled_id(text: str, keywords: tuple[str, ...]) -> str | None:
    folded = fold_diacritics(text)
    for kw in keywords:
        pattern = re.compile(rf"{kw}\s*(?:#|nr\.?|:)?\s*([A-Z0-9][A-Z0-9\-/]{{3,30}})", re.I)
        m = pattern.search(folded)
        if m:
            cand = m.group(1).strip(" .,:;")
            if any(ch.isdigit() for ch in cand):
                return cand
    return None


def _extract_payment_url(text: str, html: str, preferred_domains: tuple[str, ...]) -> str | None:
    urls = RE_URL.findall(html or "") + RE_URL.findall(text or "")
    for url in urls:
        clean = url.rstrip(".,;)")
        low = clean.lower()
        if any(dom in low for dom in preferred_domains) and any(
            tok in low for tok in ("plat", "pay", "factur", "invoice", "bill", "cont", "portal")
        ):
            return clean
    return None


def _is_payment_confirmation(subject: str, body: str) -> bool:
    combined = fold_diacritics(f"{subject}\n{body}").lower()
    return any(marker in combined for marker in PAYMENT_CONFIRMATION_MARKERS)


def _detect_provider(
    sender: str,
    subject: str,
    enabled_providers: set[str] | None,
    custom_rules: list[CustomEmailRule] | None = None,
) -> tuple[str, CustomEmailRule | None]:
    s_low = fold_diacritics(sender).lower()
    subj_low = fold_diacritics(subject).lower()

    provider_matchers: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
        (PROVIDER_VODAFONE, ("@vodafone.ro", "vodafone.ro", "myvodafone"), ("vodafone",)),
        (PROVIDER_NN, ("@nn.ro", "@nndirect.ro", "nn.ro", "nndirect"), ("nn direct", "nn asigurari", "nn pensii", "prima de asigurare")),
        (PROVIDER_ALLIANZ, ("@allianztiriac.ro", "@allianz.ro", "allianztiriac"), ("allianz", "allianz-tiriac", "allianz tiriac")),
        (PROVIDER_ORANGE, ("@orange.ro", "orange.ro"), ("orange",)),
        (PROVIDER_DIGI, ("@digi.ro", "@rcs-rds.ro", "digi.ro"), ("digi", "rcs & rds")),
        (PROVIDER_RETIM, ("@retim.ro", "retim.ro"), ("retim",)),
        (PROVIDER_HIDROELECTRICA, ("@hidroelectrica.ro", "hidroelectrica.ro"), ("hidroelectrica",)),
    ]

    for prov, sender_tokens, subj_tokens in provider_matchers:
        if enabled_providers is not None and prov not in enabled_providers:
            continue
        if any(tok in s_low for tok in sender_tokens) or any(tok in subj_low for tok in subj_tokens):
            return prov, None

    if custom_rules and (enabled_providers is None or PROVIDER_CUSTOM_EMAIL in enabled_providers):
        for rule in custom_rules:
            sc = fold_diacritics(rule.sender_contains).lower().strip()
            subjc = fold_diacritics(rule.subject_contains).lower().strip()
            if sc and sc in s_low and (not subjc or subjc in subj_low):
                return rule.provider_id, rule

    return "", None


def should_fetch_email_headers(
    sender: str,
    subject: str,
    enabled_providers: set[str] | None = None,
    custom_rules: list[CustomEmailRule] | None = None,
) -> bool:
    """Fast header check before downloading full email body and PDF attachments."""
    prov, _ = _detect_provider(sender, subject, enabled_providers, custom_rules)
    return bool(prov)


def parse_email_message(
    msg: EmailMessageInput,
    *,
    enabled_providers: set[str] | None = None,
    custom_rules: list[CustomEmailRule] | None = None,
) -> ParsedEmailEvent | None:
    """Parse an invoice or payment confirmation email (and PDF attachments) into a ParsedEmailEvent."""
    prov, custom_rule = _detect_provider(msg.sender, msg.subject, enabled_providers, custom_rules)
    if not prov:
        return None

    pdf_texts = [
        extract_pdf_text(att.data)
        for att in msg.attachments
        if att.filename.lower().endswith(".pdf") or "pdf" in att.content_type.lower()
    ]
    plain_from_html = html_to_text(msg.html_body)
    combined_body = "\n".join(part for part in (msg.text_body, plain_from_html, *pdf_texts) if part).strip()
    if not combined_body:
        combined_body = msg.subject

    if prov == PROVIDER_VODAFONE:
        return _parse_vodafone(msg, combined_body)
    if prov == PROVIDER_NN:
        return _parse_nn(msg, combined_body)
    if prov == PROVIDER_ALLIANZ:
        return _parse_allianz(msg, combined_body)
    return _parse_generic_romanian(msg, combined_body, prov, custom_rule)


def _parse_vodafone(msg: EmailMessageInput, body: str) -> ParsedEmailEvent | None:
    profile = get_default_payment_profile(PROVIDER_VODAFONE)
    invoice_id = _extract_labeled_id(body, ("factura nr", "numar factura", "serie si numar", "factura"))
    if not invoice_id:
        invoice_id = _extract_labeled_id(msg.subject, ("factura", "invoice"))
    contract_id = _extract_labeled_id(body, ("cod client", "cod abonat", "cod facturare", "cont client"))
    amount, currency = _extract_labeled_amount(
        body,
        ("total de plata", "suma de plata", "valoare factura", "total factura", "de plata"),
    )
    due_date = _extract_labeled_date(body, ("data scadenta", "scadenta", "termen de plata", "pana la data de"))
    issue_date = _extract_labeled_date(body, ("data emiterii", "data facturii", "emisa la")) or msg.received_date
    iban = _extract_iban(body)
    pay_url = _extract_payment_url(body, msg.html_body, ("vodafone.ro",)) or profile.payment_url

    if _is_payment_confirmation(msg.subject, body):
        return ParsedEmailEvent(
            kind="payment_confirmation",
            provider=PROVIDER_VODAFONE,
            invoice_id=invoice_id,
            contract_id=contract_id,
            paid_amount=amount,
            paid_date=msg.received_date or date.today(),
        )

    if amount is None and invoice_id is None:
        return None

    acc_id = contract_id or "vodafone_email"
    inv_key = invoice_id or f"vdf_{(issue_date or date.today()).isoformat()}_{amount or 0}"
    status = "overdue" if due_date and due_date < date.today() else "unpaid"

    bill = BillRecord(
        bill_key=f"{PROVIDER_VODAFONE}:{acc_id}:{inv_key}",
        provider=PROVIDER_VODAFONE,
        provider_name=profile.display_name,
        account_id=acc_id,
        account_label=f"Vodafone {contract_id}" if contract_id else "Vodafone Email",
        contract_id=contract_id,
        invoice_id=inv_key,
        title=f"Factură Vodafone {inv_key}",
        amount=amount,
        remaining_amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        status=status,
        category="telecom",
        payment_url=pay_url,
        iban=iban,
        beneficiary=profile.beneficiary,
        source="email",
        extra={"email_subject": msg.subject, "message_id": msg.message_id},
    )
    return ParsedEmailEvent(kind="bill", provider=PROVIDER_VODAFONE, bill=bill)


def _parse_nn(msg: EmailMessageInput, body: str) -> ParsedEmailEvent | None:
    profile = get_default_payment_profile(PROVIDER_NN)
    policy_id = _extract_labeled_id(body, ("polita nr", "numar polita", "contract nr", "numar contract", "polita", "contract"))
    if not policy_id:
        policy_id = _extract_labeled_id(msg.subject, ("polita", "contract", "nr"))
    invoice_id = _extract_labeled_id(body, ("nota de plata", "factura nr", "aviz de plata", "referinta")) or policy_id
    amount, currency = _extract_labeled_amount(
        body,
        ("prima de plata", "prima de asigurare", "suma de plata", "total de plata", "valoare rata", "contributie"),
    )
    due_date = _extract_labeled_date(body, ("data scadenta", "scadenta", "termen de plata", "pana la data de"))
    issue_date = _extract_labeled_date(body, ("data emiterii", "data documentului", "emisa la")) or msg.received_date
    iban = _extract_iban(body)
    pay_url = _extract_payment_url(body, msg.html_body, ("nn.ro", "nndirect.ro")) or profile.payment_url

    if _is_payment_confirmation(msg.subject, body):
        return ParsedEmailEvent(
            kind="payment_confirmation",
            provider=PROVIDER_NN,
            invoice_id=invoice_id,
            contract_id=policy_id,
            paid_amount=amount,
            paid_date=msg.received_date or date.today(),
        )

    if amount is None and invoice_id is None:
        return None

    acc_id = policy_id or "nn_email"
    due_part = due_date.isoformat() if due_date else (issue_date or date.today()).isoformat()
    inv_key = invoice_id if invoice_id and invoice_id != policy_id else f"{acc_id}_{due_part}"
    status = "overdue" if due_date and due_date < date.today() else "unpaid"

    bill = BillRecord(
        bill_key=f"{PROVIDER_NN}:{acc_id}:{inv_key}",
        provider=PROVIDER_NN,
        provider_name=profile.display_name,
        account_id=acc_id,
        account_label=f"NN Polița {policy_id}" if policy_id else "NN Asigurări",
        contract_id=policy_id,
        invoice_id=inv_key,
        title=f"Primă NN {policy_id or inv_key}",
        amount=amount,
        remaining_amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        status=status,
        category="insurance",
        payment_url=pay_url,
        iban=iban,
        beneficiary=profile.beneficiary,
        source="email",
        extra={"email_subject": msg.subject, "message_id": msg.message_id},
    )
    return ParsedEmailEvent(kind="bill", provider=PROVIDER_NN, bill=bill)


def _parse_allianz(msg: EmailMessageInput, body: str) -> ParsedEmailEvent | None:
    profile = get_default_payment_profile(PROVIDER_ALLIANZ)
    policy_id = _extract_labeled_id(body, ("polita nr", "numar polita", "serie si numar polita", "contract nr", "polita"))
    if not policy_id:
        policy_id = _extract_labeled_id(msg.subject, ("polita", "contract", "rata"))
    invoice_id = _extract_labeled_id(body, ("factura nr", "chitanta nr", "rata nr", "document de plata", "referinta")) or policy_id
    amount, currency = _extract_labeled_amount(
        body,
        ("suma de plata", "total de plata", "prima de asigurare", "valoare rata", "rata de plata", "prima de plata"),
    )
    due_date = _extract_labeled_date(body, ("data scadenta", "scadenta", "termen de plata", "pana la data de"))
    issue_date = _extract_labeled_date(body, ("data emiterii", "emisa la")) or msg.received_date
    iban = _extract_iban(body)
    pay_url = _extract_payment_url(body, msg.html_body, ("allianztiriac.ro", "allianz.ro")) or profile.payment_url

    folded_low = fold_diacritics(f"{msg.subject} {body}").lower()
    insurance_type = "Asigurare"
    if "rca" in folded_low:
        insurance_type = "RCA"
    elif "casco" in folded_low:
        insurance_type = "CASCO"
    elif "locuinta" in folded_low or "pad" in folded_low:
        insurance_type = "Locuință"
    elif "sanatate" in folded_low or "medical" in folded_low:
        insurance_type = "Sănătate"

    if _is_payment_confirmation(msg.subject, body):
        return ParsedEmailEvent(
            kind="payment_confirmation",
            provider=PROVIDER_ALLIANZ,
            invoice_id=invoice_id,
            contract_id=policy_id,
            paid_amount=amount,
            paid_date=msg.received_date or date.today(),
        )

    if amount is None and invoice_id is None:
        return None

    acc_id = policy_id or "allianz_email"
    due_part = due_date.isoformat() if due_date else (issue_date or date.today()).isoformat()
    inv_key = invoice_id if invoice_id and invoice_id != policy_id else f"{acc_id}_{due_part}"
    status = "overdue" if due_date and due_date < date.today() else "unpaid"

    bill = BillRecord(
        bill_key=f"{PROVIDER_ALLIANZ}:{acc_id}:{inv_key}",
        provider=PROVIDER_ALLIANZ,
        provider_name=profile.display_name,
        account_id=acc_id,
        account_label=f"Allianz-Țiriac {insurance_type} {policy_id or ''}".strip(),
        contract_id=policy_id,
        invoice_id=inv_key,
        title=f"Allianz-Țiriac {insurance_type} ({policy_id or inv_key})",
        amount=amount,
        remaining_amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        status=status,
        category="insurance",
        payment_url=pay_url,
        iban=iban,
        beneficiary=profile.beneficiary,
        source="email",
        extra={"insurance_type": insurance_type, "email_subject": msg.subject, "message_id": msg.message_id},
    )
    return ParsedEmailEvent(kind="bill", provider=PROVIDER_ALLIANZ, bill=bill)


def _parse_generic_romanian(
    msg: EmailMessageInput,
    body: str,
    provider: str,
    custom_rule: CustomEmailRule | None,
) -> ParsedEmailEvent | None:
    profile = get_default_payment_profile(provider)
    display_name = custom_rule.display_name if custom_rule else profile.display_name
    category = custom_rule.category if custom_rule else profile.category

    invoice_id = _extract_labeled_id(body, ("factura nr", "numar factura", "serie si numar", "factura", "document"))
    if not invoice_id:
        invoice_id = _extract_labeled_id(msg.subject, ("factura", "invoice", "nr"))
    contract_id = _extract_labeled_id(body, ("cod client", "cod abonat", "contract nr", "contract", "cod loc consum"))
    amount, currency = _extract_labeled_amount(
        body,
        ("total de plata", "suma de plata", "de plata", "valoare factura", "total factura"),
    )
    due_date = _extract_labeled_date(body, ("data scadenta", "scadenta", "termen de plata", "pana la data de"))
    issue_date = _extract_labeled_date(body, ("data emiterii", "data facturii", "emisa la")) or msg.received_date
    iban = _extract_iban(body) or (custom_rule.iban if custom_rule else None)
    beneficiary = (custom_rule.beneficiary if custom_rule and custom_rule.beneficiary else None) or profile.beneficiary
    pay_url = (custom_rule.payment_url if custom_rule and custom_rule.payment_url else None) or profile.payment_url

    if _is_payment_confirmation(msg.subject, body):
        return ParsedEmailEvent(
            kind="payment_confirmation",
            provider=provider,
            invoice_id=invoice_id,
            contract_id=contract_id,
            paid_amount=amount,
            paid_date=msg.received_date or date.today(),
        )

    if amount is None and invoice_id is None:
        return None

    acc_id = contract_id or f"{provider}_email"
    inv_key = invoice_id or f"{provider}_{(issue_date or date.today()).isoformat()}_{amount or 0}"
    status = "overdue" if due_date and due_date < date.today() else "unpaid"

    bill = BillRecord(
        bill_key=f"{provider}:{acc_id}:{inv_key}",
        provider=provider,
        provider_name=display_name,
        account_id=acc_id,
        account_label=f"{display_name} {contract_id}" if contract_id else display_name,
        contract_id=contract_id,
        invoice_id=inv_key,
        title=f"Factură {display_name} {inv_key}",
        amount=amount,
        remaining_amount=amount,
        currency=currency,
        issue_date=issue_date,
        due_date=due_date,
        status=status,
        category=category,
        payment_url=pay_url,
        iban=iban,
        beneficiary=beneficiary,
        source="email",
        extra={"email_subject": msg.subject, "message_id": msg.message_id},
    )
    return ParsedEmailEvent(kind="bill", provider=provider, bill=bill)
