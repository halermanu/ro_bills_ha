"""Constants for the RO Bills Home Assistant integration."""

from __future__ import annotations

DOMAIN = "ro_bills"
PLATFORMS: list[str] = ["sensor", "binary_sensor", "button", "number"]

ENTRY_TYPE_HUB = "hub"
ENTRY_TYPE_DIRECT = "direct_provider"
ENTRY_TYPE_EMAIL = "email_imap"
ENTRY_TYPE_MANUAL = "manual"

PROVIDER_HUB = "hub"
PROVIDER_ORANGE = "orange"
PROVIDER_VODAFONE = "vodafone"
PROVIDER_DIGI = "digi"
PROVIDER_RETIM = "retim"
PROVIDER_HIDROELECTRICA = "hidroelectrica"
PROVIDER_NN = "nn"
PROVIDER_ALLIANZ = "allianz_tiriac"
PROVIDER_EMAIL_IMAP = "email_imap"
PROVIDER_MANUAL = "manual"
PROVIDER_CUSTOM_EMAIL = "custom_email"

DIRECT_PROVIDERS = (
    PROVIDER_HIDROELECTRICA,
    PROVIDER_ORANGE,
    PROVIDER_DIGI,
    PROVIDER_RETIM,
)

EMAIL_SUPPORTED_PROVIDERS = (
    PROVIDER_VODAFONE,
    PROVIDER_NN,
    PROVIDER_ALLIANZ,
    PROVIDER_ORANGE,
    PROVIDER_DIGI,
    PROVIDER_RETIM,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_CUSTOM_EMAIL,
)

ALL_PROVIDERS = (
    PROVIDER_ORANGE,
    PROVIDER_VODAFONE,
    PROVIDER_DIGI,
    PROVIDER_RETIM,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_NN,
    PROVIDER_ALLIANZ,
    PROVIDER_MANUAL,
    PROVIDER_CUSTOM_EMAIL,
)

CONF_ENTRY_TYPE = "entry_type"
CONF_PROVIDER = "provider"
CONF_ACCOUNT_NAME = "account_name"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL_HOURS = "scan_interval_hours"

CONF_IMAP_PRESET = "imap_preset"
CONF_IMAP_HOST = "imap_host"
CONF_IMAP_PORT = "imap_port"
CONF_IMAP_FOLDER = "imap_folder"
CONF_IMAP_LOOKBACK_DAYS = "imap_lookback_days"
CONF_IMAP_PROVIDERS = "imap_providers"
CONF_CUSTOM_EMAIL_RULES = "custom_email_rules"

CONF_DIGI_COOKIES = "digi_cookies"
CONF_DIGI_ACCOUNT_ID = "digi_account_id"
CONF_DIGI_ACCOUNT_LABEL = "digi_account_label"
CONF_DIGI_HISTORY_LIMIT = "digi_history_limit"

CONF_HIDRO_VERIFY_SSL = "hidro_verify_ssl"
CONF_ORANGE_CLIENT_ID = "orange_client_id"
CONF_ORANGE_CLIENT_SECRET = "orange_client_secret"
CONF_ORANGE_APP_VERSION = "orange_app_version"

CONF_NOTIFY_SERVICE = "notify_service"
CONF_DUE_REMINDER_DAYS = "due_reminder_days"
CONF_ENABLE_PAGO_SHORTCUT = "enable_pago_shortcut"

CONF_IBAN = "iban"
CONF_BENEFICIARY = "beneficiary"
CONF_PAYMENT_URL = "payment_url"
CONF_PAYMENT_REF_TEMPLATE = "payment_ref_template"

DEFAULT_SCAN_INTERVAL_HOURS = 6
MIN_SCAN_INTERVAL_HOURS = 1
MAX_SCAN_INTERVAL_HOURS = 24

DEFAULT_IMAP_PORT = 993
DEFAULT_IMAP_FOLDER = "INBOX"
DEFAULT_IMAP_LOOKBACK_DAYS = 90
MIN_IMAP_LOOKBACK_DAYS = 7
MAX_IMAP_LOOKBACK_DAYS = 365

DEFAULT_DIGI_HISTORY_LIMIT = 6
MIN_DIGI_HISTORY_LIMIT = 1
MAX_DIGI_HISTORY_LIMIT = 24

DEFAULT_DUE_REMINDER_DAYS = 5

IMAP_PRESETS: dict[str, dict[str, str | int]] = {
    "gmail": {"host": "imap.gmail.com", "port": 993, "label": "Gmail (imap.gmail.com)"},
    "outlook": {"host": "outlook.office365.com", "port": 993, "label": "Outlook / Hotmail (outlook.office365.com)"},
    "yahoo": {"host": "imap.mail.yahoo.com", "port": 993, "label": "Yahoo Mail (imap.mail.yahoo.com)"},
    "icloud": {"host": "imap.mail.me.com", "port": 993, "label": "iCloud Mail (imap.mail.me.com)"},
    "custom": {"host": "", "port": 993, "label": "Custom IMAP Server"},
}

SIGNAL_LEDGER_UPDATED = f"{DOMAIN}_ledger_updated"

EVENT_NEW_BILL = f"{DOMAIN}_new_bill"
EVENT_BILL_DUE_SOON = f"{DOMAIN}_bill_due_soon"
EVENT_BILL_OVERDUE = f"{DOMAIN}_bill_overdue"

SERVICE_REFRESH_ALL = "refresh_all"
SERVICE_MARK_BILL_PAID = "mark_bill_paid"
SERVICE_ADD_MANUAL_BILL = "add_manual_bill"
SERVICE_DELETE_BILL = "delete_bill"
SERVICE_UPDATE_PAYMENT_PROFILE = "update_payment_profile"
SERVICE_SUBMIT_HIDRO_READING = "submit_hidroelectrica_reading"

LEDGER_STORAGE_KEY = f"{DOMAIN}.ledger"
LEDGER_STORAGE_VERSION = 1

CARD_URL_PATH = f"/{DOMAIN}/ro-bills-card.js"
