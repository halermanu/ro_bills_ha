"""Number entities for Hidroelectrica self-meter reading input via GUI."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_ENTRY_TYPE, DOMAIN, ENTRY_TYPE_HUB, PROVIDER_HIDROELECTRICA
from .coordinator import RoBillsCoordinator
from .models import AccountSnapshot


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NumberEntity inputs for Hidroelectrica accounts."""
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
        return

    domain_data = hass.data[DOMAIN]
    domain_data.setdefault("reading_inputs", {})
    coordinator: RoBillsCoordinator = domain_data["coordinators"][entry.entry_id]
    accounts = coordinator.data.accounts if coordinator.data else []

    entities: list[NumberEntity] = [
        RoBillsHidroReadingInputNumber(coordinator, entry, acc)
        for acc in accounts
        if acc.provider == PROVIDER_HIDROELECTRICA
    ]
    if entities:
        async_add_entities(entities)


class RoBillsHidroReadingInputNumber(CoordinatorEntity[RoBillsCoordinator], NumberEntity):
    """GUI input box for Hidroelectrica meter index."""

    _attr_has_entity_name = True
    _attr_name = "Meter Reading Input"
    _attr_native_unit_of_measurement = "kWh"
    _attr_native_min_value = 0.0
    _attr_native_max_value = 9999999.0
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:numeric"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._account = account
        self._store_key = f"{entry.entry_id}:{account.account_id}"
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_reading_input"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{account.provider}_{account.account_id}")},
            name=f"{account.provider_name} — {account.label}",
            manufacturer=account.provider_name,
            model=account.category.title(),
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> float | None:
        readings = self.hass.data.get(DOMAIN, {}).get("reading_inputs", {})
        if self._store_key in readings:
            return float(readings[self._store_key])
        idx = self._account.extra.get("meter_index")
        return float(idx) if idx is not None else 0.0

    async def async_set_native_value(self, value: float) -> None:
        self.hass.data.setdefault(DOMAIN, {}).setdefault("reading_inputs", {})[self._store_key] = float(value)
        self.async_write_ha_state()
