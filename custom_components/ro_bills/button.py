"""Button entities for RO Bills actions (refresh, mark paid, submit Hidroelectrica reading)."""

from __future__ import annotations

from datetime import date

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_HUB,
    PROVIDER_HIDROELECTRICA,
    SIGNAL_LEDGER_UPDATED,
)
from .coordinator import RoBillsCoordinator
from .models import AccountSnapshot
from .providers.hidroelectrica import HidroelectricaProviderClient


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RO Bills button entities."""
    domain_data = hass.data[DOMAIN]
    coordinator: RoBillsCoordinator = domain_data["coordinators"][entry.entry_id]

    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
        async_add_entities([RoBillsHubRefreshAllButton(coordinator)])
        return

    entities: list[ButtonEntity] = [RoBillsEntryRefreshButton(coordinator, entry)]
    accounts = coordinator.data.accounts if coordinator.data else []
    for acc in accounts:
        entities.append(RoBillsMarkLatestPaidButton(coordinator, entry, acc))
        if acc.provider == PROVIDER_HIDROELECTRICA:
            entities.append(RoBillsSubmitHidroReadingButton(coordinator, entry, acc))
    async_add_entities(entities)


class RoBillsHubRefreshAllButton(CoordinatorEntity[RoBillsCoordinator], ButtonEntity):
    """Button that refreshes all configured RO Bills coordinators."""

    _attr_has_entity_name = True
    _attr_name = "Refresh All Providers"
    _attr_unique_id = f"{DOMAIN}_hub_refresh_all"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: RoBillsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "hub")},
            name="RO Bills Hub",
            manufacturer="RO Bills",
            model="Local Bills Ledger",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_press(self) -> None:
        coordinators: dict[str, RoBillsCoordinator] = self.hass.data.get(DOMAIN, {}).get("coordinators", {})
        for coord in coordinators.values():
            await coord.async_request_refresh()


class RoBillsEntryRefreshButton(CoordinatorEntity[RoBillsCoordinator], ButtonEntity):
    """Button that refreshes a single provider entry."""

    _attr_has_entity_name = True
    _attr_name = "Refresh"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_refresh"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="RO Bills",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class RoBillsMarkLatestPaidButton(CoordinatorEntity[RoBillsCoordinator], ButtonEntity):
    """Button that marks the latest unpaid bill of an account as paid locally."""

    _attr_has_entity_name = True
    _attr_name = "Mark Latest Bill Paid"
    _attr_icon = "mdi:check-circle-outline"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator)
        self._account = account
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_mark_latest_paid"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{account.provider}_{account.account_id}")},
            name=f"{account.provider_name} — {account.label}",
            manufacturer=account.provider_name,
            model=account.category.title(),
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_press(self) -> None:
        today = date.today()
        unpaid = [
            b
            for b in self.coordinator.ledger.state.bills.values()
            if b.provider == self._account.provider
            and b.account_id == self._account.account_id
            and b.effective_status(today) in {"unpaid", "overdue"}
        ]
        if not unpaid:
            return
        unpaid.sort(key=lambda b: (b.due_date or date.max, b.issue_date or date.min))
        await self.coordinator.ledger.async_set_bill_paid(unpaid[0].bill_key, True)
        async_dispatcher_send(self.hass, SIGNAL_LEDGER_UPDATED)


class RoBillsSubmitHidroReadingButton(CoordinatorEntity[RoBillsCoordinator], ButtonEntity):
    """Button that submits the GUI NumberEntity reading to Hidroelectrica."""

    _attr_has_entity_name = True
    _attr_name = "Submit Meter Reading"
    _attr_icon = "mdi:send-check"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._account = account
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_submit_reading"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{account.provider}_{account.account_id}")},
            name=f"{account.provider_name} — {account.label}",
            manufacturer=account.provider_name,
            model=account.category.title(),
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_press(self) -> None:
        readings = self.hass.data.get(DOMAIN, {}).get("reading_inputs", {})
        key = f"{self._entry.entry_id}:{self._account.account_id}"
        val = readings.get(key)
        if val is None or val <= 0:
            raise HomeAssistantError("Enter a valid positive meter reading first in 'Meter Reading Input'.")
        if not isinstance(self.coordinator.client, HidroelectricaProviderClient):
            raise HomeAssistantError("Hidroelectrica client is not active.")
        await self.coordinator.client.async_submit_reading(self._account.account_id, val)
        await self.coordinator.async_request_refresh()
