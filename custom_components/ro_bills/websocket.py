"""WebSocket API for RO Bills Lovelace card."""

from __future__ import annotations

from datetime import date
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_ENABLE_PAGO_SHORTCUT,
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
)
from .storage import BillsLedgerStore


def _get_pago_shortcut_setting(hass: HomeAssistant) -> bool:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
            merged = {**entry.data, **entry.options}
            return bool(merged.get(CONF_ENABLE_PAGO_SHORTCUT, True))
    return True


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/dashboard_payload",
    }
)
@websocket_api.async_response
async def ws_dashboard_payload(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return full bills ledger, accounts, payment profiles, and QR SVGs."""
    domain_data = hass.data.get(DOMAIN, {})
    ledger: BillsLedgerStore | None = domain_data.get("ledger")
    if ledger is None:
        connection.send_result(msg["id"], {"revision": 0, "summary": {}, "accounts": [], "bills": [], "payment_profiles": {}})
        return

    await ledger.async_load()
    enable_pago = _get_pago_shortcut_setting(hass)
    payload = ledger.state.build_dashboard_payload(
        today=date.today(),
        enable_pago_shortcut=enable_pago,
    )
    connection.send_result(msg["id"], payload)


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register RO Bills WebSocket commands once."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("ws_registered"):
        return
    websocket_api.async_register_command(hass, ws_dashboard_payload)
    domain_data["ws_registered"] = True
