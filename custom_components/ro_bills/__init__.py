"""RO Bills Home Assistant integration setup, static card, and services."""

from __future__ import annotations

from datetime import date
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from .const import (
    CARD_URL_PATH,
    DOMAIN,
    PLATFORMS,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_MANUAL,
    SERVICE_ADD_MANUAL_BILL,
    SERVICE_DELETE_BILL,
    SERVICE_MARK_BILL_PAID,
    SERVICE_REFRESH_ALL,
    SERVICE_SUBMIT_HIDRO_READING,
    SERVICE_UPDATE_PAYMENT_PROFILE,
    SIGNAL_LEDGER_UPDATED,
)
from .models import BillRecord, parse_date_iso
from .payment import get_default_payment_profile, validate_iban
from .storage import BillsLedgerStore

try:
    import voluptuous as vol
    from homeassistant.components.http import StaticPathConfig
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.const import Platform
    from homeassistant.core import HomeAssistant, ServiceCall
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import config_validation as cv
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    from .coordinator import RoBillsCoordinator
    from .providers.hidroelectrica import HidroelectricaProviderClient
    from .websocket import async_register_websocket_commands

    HAS_HOMEASSISTANT = True
    HA_PLATFORMS = [Platform(p) for p in PLATFORMS]
except ImportError:  # pragma: no cover - allows pure-Python unit tests without HA
    HAS_HOMEASSISTANT = False
    HA_PLATFORMS = []  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)


async def _async_register_static_card(hass: HomeAssistant) -> None:
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("static_registered"):
        return
    www_file = Path(__file__).parent / "www" / "ro-bills-card.js"
    if not www_file.exists() or not hasattr(hass, "http") or hass.http is None:
        return
    if hasattr(hass.http, "async_register_static_paths"):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL_PATH, str(www_file), cache_headers=False)]
        )
    else:  # pragma: no cover - legacy HA fallback
        hass.http.register_static_path(CARD_URL_PATH, str(www_file), cache_headers=False)
    domain_data["static_registered"] = True


def _register_services(hass: HomeAssistant) -> None:
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("services_registered"):
        return

    async def handle_refresh_all(call: ServiceCall) -> None:
        coordinators: dict[str, RoBillsCoordinator] = domain_data.get("coordinators", {})
        for coord in coordinators.values():
            await coord.async_request_refresh()

    async def handle_mark_bill_paid(call: ServiceCall) -> None:
        ledger: BillsLedgerStore = domain_data["ledger"]
        bill_key = str(call.data["bill_key"])
        paid = bool(call.data.get("paid", True))
        ref = call.data.get("payment_reference")
        amt = call.data.get("paid_amount")
        try:
            await ledger.async_set_bill_paid(
                bill_key,
                paid,
                payment_reference=str(ref) if ref is not None else None,
                paid_amount=float(amt) if amt is not None else None,
            )
        except KeyError as err:
            raise HomeAssistantError(str(err)) from err
        async_dispatcher_send(hass, SIGNAL_LEDGER_UPDATED)

    async def handle_add_manual_bill(call: ServiceCall) -> None:
        ledger: BillsLedgerStore = domain_data["ledger"]
        provider = str(call.data.get("provider") or PROVIDER_MANUAL).strip()
        profile = ledger.state.get_payment_profile(provider)
        title = str(call.data["title"]).strip()
        invoice_id = str(call.data.get("invoice_id") or uuid4().hex[:8].upper()).strip()
        amount = float(call.data["amount"])
        currency = str(call.data.get("currency") or "RON").upper().strip()
        due_dt = parse_date_iso(call.data.get("due_date"))
        issue_dt = parse_date_iso(call.data.get("issue_date")) or date.today()
        iban_raw = call.data.get("iban")
        iban = validate_iban(str(iban_raw)) if iban_raw else None
        if iban_raw and not iban:
            raise HomeAssistantError(f"Invalid IBAN: {iban_raw}")
        payment_url = str(call.data.get("payment_url") or "").strip() or profile.payment_url
        beneficiary = str(call.data.get("beneficiary") or "").strip() or profile.beneficiary
        account_id = str(call.data.get("account_id") or "manual").strip()
        contract_id = str(call.data.get("contract_id") or "").strip() or None
        bill_key = f"{provider}:{account_id}:{invoice_id}"
        status = "overdue" if due_dt and due_dt < date.today() else "unpaid"

        bill = BillRecord(
            bill_key=bill_key,
            provider=provider,
            provider_name=profile.display_name or get_default_payment_profile(provider).display_name,
            account_id=account_id,
            account_label=str(call.data.get("account_label") or account_id),
            contract_id=contract_id,
            invoice_id=invoice_id,
            title=title,
            amount=round(amount, 2),
            remaining_amount=round(amount, 2),
            currency=currency,
            issue_date=issue_dt,
            due_date=due_dt,
            status=status,
            category=profile.category,
            payment_url=payment_url,
            iban=iban,
            beneficiary=beneficiary,
            source="manual",
        )
        await ledger.async_add_manual_bill(bill)
        async_dispatcher_send(hass, SIGNAL_LEDGER_UPDATED)

    async def handle_delete_bill(call: ServiceCall) -> None:
        ledger: BillsLedgerStore = domain_data["ledger"]
        bill_key = str(call.data["bill_key"])
        removed = await ledger.async_delete_bill(bill_key)
        if not removed:
            raise HomeAssistantError(f"Bill not found: {bill_key}")
        async_dispatcher_send(hass, SIGNAL_LEDGER_UPDATED)

    async def handle_update_payment_profile(call: ServiceCall) -> None:
        ledger: BillsLedgerStore = domain_data["ledger"]
        provider = str(call.data["provider"]).strip()
        overrides: dict[str, Any] = {}
        for field in ("iban", "beneficiary", "payment_url", "reference_template"):
            if field in call.data:
                overrides[field] = call.data[field]
        try:
            await ledger.async_set_payment_profile(provider, overrides)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        async_dispatcher_send(hass, SIGNAL_LEDGER_UPDATED)

    async def handle_submit_hidro_reading(call: ServiceCall) -> None:
        account_id = str(call.data["account_id"]).strip()
        reading = float(call.data["reading"])
        coordinators: dict[str, RoBillsCoordinator] = domain_data.get("coordinators", {})
        target_coord = next(
            (
                c for c in coordinators.values()
                if c.provider_key == PROVIDER_HIDROELECTRICA
                and isinstance(c.client, HidroelectricaProviderClient)
            ),
            None,
        )
        if target_coord is None:
            raise HomeAssistantError("No Hidroelectrica integration entry is configured")
        await target_coord.client.async_submit_reading(account_id, reading)
        await target_coord.async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_REFRESH_ALL, handle_refresh_all, schema=vol.Schema({}))
    hass.services.async_register(
        DOMAIN,
        SERVICE_MARK_BILL_PAID,
        handle_mark_bill_paid,
        schema=vol.Schema(
            {
                vol.Required("bill_key"): cv.string,
                vol.Optional("paid", default=True): cv.boolean,
                vol.Optional("payment_reference"): cv.string,
                vol.Optional("paid_amount"): vol.Coerce(float),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ADD_MANUAL_BILL,
        handle_add_manual_bill,
        schema=vol.Schema(
            {
                vol.Required("provider", default=PROVIDER_MANUAL): cv.string,
                vol.Required("title"): cv.string,
                vol.Required("amount"): vol.Coerce(float),
                vol.Optional("currency", default="RON"): cv.string,
                vol.Optional("invoice_id"): cv.string,
                vol.Optional("contract_id"): cv.string,
                vol.Optional("account_id"): cv.string,
                vol.Optional("account_label"): cv.string,
                vol.Optional("due_date"): cv.string,
                vol.Optional("issue_date"): cv.string,
                vol.Optional("iban"): cv.string,
                vol.Optional("beneficiary"): cv.string,
                vol.Optional("payment_url"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_BILL,
        handle_delete_bill,
        schema=vol.Schema({vol.Required("bill_key"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_PAYMENT_PROFILE,
        handle_update_payment_profile,
        schema=vol.Schema(
            {
                vol.Required("provider"): cv.string,
                vol.Optional("iban"): cv.string,
                vol.Optional("beneficiary"): cv.string,
                vol.Optional("payment_url"): cv.string,
                vol.Optional("reference_template"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SUBMIT_HIDRO_READING,
        handle_submit_hidro_reading,
        schema=vol.Schema(
            {
                vol.Required("account_id"): cv.string,
                vol.Required("reading"): vol.Coerce(float),
            }
        ),
    )
    domain_data["services_registered"] = True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up RO Bills from a ConfigEntry."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if "ledger" not in domain_data:
        ledger = BillsLedgerStore(hass)
        await ledger.async_load()
        domain_data["ledger"] = ledger
    else:
        ledger = domain_data["ledger"]

    domain_data.setdefault("coordinators", {})

    await _async_register_static_card(hass)
    async_register_websocket_commands(hass)
    _register_services(hass)

    coordinator = RoBillsCoordinator(hass, entry, ledger)
    await coordinator.async_config_entry_first_refresh()

    domain_data["coordinators"][entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))

    await hass.config_entries.async_forward_entry_setups(entry, HA_PLATFORMS)
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload ConfigEntry when options change via GUI."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a RO Bills ConfigEntry cleanly."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, HA_PLATFORMS)
    if unload_ok:
        domain_data = hass.data.get(DOMAIN, {})
        coordinators: dict[str, RoBillsCoordinator] = domain_data.get("coordinators", {})
        coord = coordinators.pop(entry.entry_id, None)
        if coord is not None:
            await coord.async_close()
    return unload_ok
