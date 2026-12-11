"""Binary sensor entities for RO Bills."""

from __future__ import annotations

from datetime import date

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RO Bills binary sensor entities."""
    coordinator: RoBillsCoordinator = hass.data[DOMAIN]["coordinators"][entry.entry_id]
    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
        async_add_entities(
            [
                RoBillsHubHasOverdueBinarySensor(coordinator),
                RoBillsHubHasUnpaidBinarySensor(coordinator),
            ]
        )
        return

    entities: list[BinarySensorEntity] = []
    accounts = coordinator.data.accounts if coordinator.data else []
    for acc in accounts:
        entities.append(RoBillsAccountOverdueBinarySensor(coordinator, entry, acc))
        if acc.provider == PROVIDER_HIDROELECTRICA:
            entities.append(RoBillsHidroReadingOpenBinarySensor(coordinator, entry, acc))
    async_add_entities(entities)


class _LedgerListeningBinarySensor(CoordinatorEntity[RoBillsCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_LEDGER_UPDATED, self._handle_ledger_update)
        )

    @callback
    def _handle_ledger_update(self) -> None:
        self.async_write_ha_state()


class RoBillsHubHasOverdueBinarySensor(_LedgerListeningBinarySensor):
    """On when any bill across the ledger is overdue."""

    _attr_name = "Has Overdue Bills"
    _attr_unique_id = f"{DOMAIN}_hub_has_overdue"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: RoBillsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "hub")},
            name="RO Bills Hub",
            manufacturer="RO Bills",
            model="Local Bills Ledger",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def is_on(self) -> bool:
        return int(self.coordinator.ledger.state.get_summary(date.today()).get("overdue_count", 0)) > 0


class RoBillsHubHasUnpaidBinarySensor(_LedgerListeningBinarySensor):
    """On when there is at least one unpaid or overdue bill."""

    _attr_name = "Has Unpaid Bills"
    _attr_unique_id = f"{DOMAIN}_hub_has_unpaid"
    _attr_icon = "mdi:cash-clock"

    def __init__(self, coordinator: RoBillsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "hub")},
            name="RO Bills Hub",
            manufacturer="RO Bills",
            model="Local Bills Ledger",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def is_on(self) -> bool:
        return int(self.coordinator.ledger.state.get_summary(date.today()).get("unpaid_count", 0)) > 0


class RoBillsAccountOverdueBinarySensor(_LedgerListeningBinarySensor):
    """On when an account has any overdue bill."""

    _attr_name = "Overdue Bill"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator)
        self._account = account
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_overdue"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{account.provider}_{account.account_id}")},
            name=f"{account.provider_name} — {account.label}",
            manufacturer=account.provider_name,
            model=account.category.title(),
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def is_on(self) -> bool:
        today = date.today()
        return any(
            b.effective_status(today) == "overdue"
            for b in self.coordinator.ledger.state.bills.values()
            if b.provider == self._account.provider and b.account_id == self._account.account_id
        )


class RoBillsHidroReadingOpenBinarySensor(_LedgerListeningBinarySensor):
    """On when Hidroelectrica self-meter reading window is open."""

    _attr_name = "Self Meter Reading Open"
    _attr_icon = "mdi:calendar-check"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._account = account
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_reading_open"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{account.provider}_{account.account_id}")},
            name=f"{account.provider_name} — {account.label}",
            manufacturer=account.provider_name,
            model=account.category.title(),
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def is_on(self) -> bool:
        key = f"{self._entry.entry_id}:{self._account.provider}:{self._account.account_id}"
        acc = self.coordinator.ledger.state.accounts.get(key, self._account)
        return bool(acc.meter_reading_open)
