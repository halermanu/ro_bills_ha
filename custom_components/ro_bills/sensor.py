"""Sensor entities for RO Bills Hub and provider accounts."""

from __future__ import annotations

from datetime import date
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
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
from .models import AccountSnapshot, BillRecord


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RO Bills sensor entities."""
    domain_data = hass.data[DOMAIN]
    coordinator: RoBillsCoordinator = domain_data["coordinators"][entry.entry_id]

    if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
        async_add_entities(
            [
                RoBillsHubTotalUnpaidSensor(coordinator),
                RoBillsHubUnpaidCountSensor(coordinator),
                RoBillsHubNextDueDateSensor(coordinator),
                RoBillsHubPaidThisMonthSensor(coordinator),
            ]
        )
        return

    entities: list[SensorEntity] = []
    snapshot = coordinator.data
    accounts = snapshot.accounts if snapshot else []

    if accounts:
        for acc in accounts:
            entities.extend(
                [
                    RoBillsAccountBalanceSensor(coordinator, entry, acc),
                    RoBillsAccountLatestAmountSensor(coordinator, entry, acc),
                    RoBillsAccountNextDueDateSensor(coordinator, entry, acc),
                    RoBillsAccountUnpaidCountSensor(coordinator, entry, acc),
                    RoBillsAccountLatestStatusSensor(coordinator, entry, acc),
                ]
            )
            if acc.provider == PROVIDER_HIDROELECTRICA:
                entities.extend(
                    [
                        RoBillsHidroConsumptionSensor(coordinator, entry, acc),
                        RoBillsHidroMeterIndexSensor(coordinator, entry, acc),
                        RoBillsHidroInjectedIndexSensor(coordinator, entry, acc),
                    ]
                )
    else:
        entities.append(RoBillsEntrySummarySensor(coordinator, entry))

    async_add_entities(entities)


class _LedgerListeningCoordinatorEntity(CoordinatorEntity[RoBillsCoordinator], SensorEntity):
    """Base sensor that refreshes when either coordinator polls or local ledger updates."""

    _attr_has_entity_name = True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LEDGER_UPDATED,
                self._handle_ledger_update,
            )
        )

    @callback
    def _handle_ledger_update(self) -> None:
        self.async_write_ha_state()


class _HubBaseSensor(_LedgerListeningCoordinatorEntity):
    """Base sensor for the global RO Bills Hub."""

    def __init__(self, coordinator: RoBillsCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "hub")},
            name="RO Bills Hub",
            manufacturer="RO Bills",
            model="Local Bills Ledger",
            entry_type=DeviceEntryType.SERVICE,
        )

    def _summary(self) -> dict[str, Any]:
        return self.coordinator.ledger.state.get_summary(date.today())


class RoBillsHubTotalUnpaidSensor(_HubBaseSensor):
    """Total unpaid RON across all connected providers and manual bills."""

    _attr_name = "Total Unpaid"
    _attr_unique_id = f"{DOMAIN}_hub_total_unpaid"
    _attr_native_unit_of_measurement = "RON"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:cash-multiple"

    @property
    def native_value(self) -> float:
        return float(self._summary().get("total_unpaid_ron", 0.0))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self._summary()
        return {
            "transport": "websocket",
            "payload_revision": s.get("revision", 1),
            "unpaid_count": s.get("unpaid_count", 0),
            "overdue_count": s.get("overdue_count", 0),
            "total_bills": s.get("total_bills", 0),
            "next_due_date": s.get("next_due_date"),
        }


class RoBillsHubUnpaidCountSensor(_HubBaseSensor):
    """Count of unpaid + overdue bills."""

    _attr_name = "Unpaid Bills Count"
    _attr_unique_id = f"{DOMAIN}_hub_unpaid_count"
    _attr_native_unit_of_measurement = "bills"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:file-document-alert-outline"

    @property
    def native_value(self) -> int:
        return int(self._summary().get("unpaid_count", 0))


class RoBillsHubNextDueDateSensor(_HubBaseSensor):
    """Earliest upcoming due date across unpaid bills."""

    _attr_name = "Next Due Date"
    _attr_unique_id = f"{DOMAIN}_hub_next_due_date"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-alert"

    @property
    def native_value(self) -> date | None:
        raw = self._summary().get("next_due_date")
        return date.fromisoformat(raw) if isinstance(raw, str) and raw else None


class RoBillsHubPaidThisMonthSensor(_HubBaseSensor):
    """Total RON marked paid or paid upstream in the current month."""

    _attr_name = "Paid This Month"
    _attr_unique_id = f"{DOMAIN}_hub_paid_this_month"
    _attr_native_unit_of_measurement = "RON"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:check-decagram"

    @property
    def native_value(self) -> float:
        return float(self._summary().get("paid_this_month_ron", 0.0))


class _AccountBaseSensor(_LedgerListeningCoordinatorEntity):
    """Base sensor tied to a specific provider account."""

    def __init__(
        self,
        coordinator: RoBillsCoordinator,
        entry: ConfigEntry,
        account: AccountSnapshot,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._account = account
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{account.provider}_{account.account_id}")},
            name=f"{account.provider_name} — {account.label}",
            manufacturer=account.provider_name,
            model=account.category.title(),
            entry_type=DeviceEntryType.SERVICE,
        )

    def _account_bills(self) -> list[BillRecord]:
        return [
            b
            for b in self.coordinator.ledger.state.bills.values()
            if b.provider == self._account.provider and b.account_id == self._account.account_id
        ]

    def _latest_bill(self) -> BillRecord | None:
        bills = self._account_bills()
        if not bills:
            return None
        return sorted(
            bills,
            key=lambda b: (b.issue_date or date.min, b.due_date or date.min, b.bill_key),
            reverse=True,
        )[0]

    def _live_account(self) -> AccountSnapshot:
        key = f"{self._entry.entry_id}:{self._account.provider}:{self._account.account_id}"
        return self.coordinator.ledger.state.accounts.get(key, self._account)


class RoBillsAccountBalanceSensor(_AccountBaseSensor):
    """Current unpaid balance for an account."""

    _attr_name = "Balance Due"
    _attr_native_unit_of_measurement = "RON"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:currency-usd"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_balance_due"

    @property
    def native_value(self) -> float:
        today = date.today()
        bills = [
            b
            for b in self._account_bills()
            if b.effective_status(today) in {"unpaid", "overdue"} and (b.currency or "RON").upper() == "RON"
        ]
        return round(sum(b.effective_remaining() for b in bills), 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        acc = self._live_account()
        return {
            "provider": acc.provider,
            "account_id": acc.account_id,
            "contract_id": acc.contract_id,
            "address": acc.address,
        }


class RoBillsAccountLatestAmountSensor(_AccountBaseSensor):
    """Latest invoice amount for an account."""

    _attr_name = "Latest Bill Amount"
    _attr_native_unit_of_measurement = "RON"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_icon = "mdi:receipt-text"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_latest_amount"

    @property
    def native_value(self) -> float | None:
        latest = self._latest_bill()
        return latest.amount if latest else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        latest = self._latest_bill()
        if not latest:
            return {}
        return {
            "invoice_id": latest.invoice_id,
            "currency": latest.currency,
            "issue_date": latest.issue_date.isoformat() if latest.issue_date else None,
            "due_date": latest.due_date.isoformat() if latest.due_date else None,
        }


class RoBillsAccountNextDueDateSensor(_AccountBaseSensor):
    """Earliest unpaid due date for an account."""

    _attr_name = "Next Due Date"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_next_due_date"

    @property
    def native_value(self) -> date | None:
        today = date.today()
        dates = [
            b.due_date
            for b in self._account_bills()
            if b.due_date is not None and b.effective_status(today) in {"unpaid", "overdue"}
        ]
        return min(dates) if dates else None


class RoBillsAccountUnpaidCountSensor(_AccountBaseSensor):
    """Count of unpaid bills for an account."""

    _attr_name = "Unpaid Bills"
    _attr_native_unit_of_measurement = "bills"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:counter"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_unpaid_count"

    @property
    def native_value(self) -> int:
        today = date.today()
        return sum(1 for b in self._account_bills() if b.effective_status(today) in {"unpaid", "overdue"})


class RoBillsAccountLatestStatusSensor(_AccountBaseSensor):
    """Effective status of the latest bill for an account."""

    _attr_name = "Latest Bill Status"
    _attr_icon = "mdi:list-status"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_latest_status"

    @property
    def native_value(self) -> str:
        latest = self._latest_bill()
        return latest.effective_status(date.today()) if latest else "none"


class RoBillsHidroConsumptionSensor(_AccountBaseSensor):
    """Monthly electricity consumption (kWh) from Hidroelectrica."""

    _attr_name = "Monthly Consumption"
    _attr_native_unit_of_measurement = "kWh"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_icon = "mdi:lightning-bolt"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_monthly_kwh"

    @property
    def native_value(self) -> float | None:
        val = self._live_account().extra.get("monthly_kwh")
        return float(val) if val is not None else None


class RoBillsHidroMeterIndexSensor(_AccountBaseSensor):
    """Latest meter index (1.8.0) in kWh from Hidroelectrica."""

    _attr_name = "Meter Index"
    _attr_native_unit_of_measurement = "kWh"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:counter"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_meter_index"

    @property
    def native_value(self) -> float | None:
        val = self._live_account().extra.get("meter_index")
        return float(val) if val is not None else None


class RoBillsHidroInjectedIndexSensor(_AccountBaseSensor):
    """Latest injected energy index (1.8.0_P) for prosumers."""

    _attr_name = "Injected Energy Index"
    _attr_native_unit_of_measurement = "kWh"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:solar-power"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry, account: AccountSnapshot) -> None:
        super().__init__(coordinator, entry, account)
        self._attr_unique_id = f"{entry.entry_id}_{account.provider}_{account.account_id}_injected_index"

    @property
    def native_value(self) -> float | None:
        val = self._live_account().extra.get("injected_index")
        return float(val) if val is not None else None


class RoBillsEntrySummarySensor(_LedgerListeningCoordinatorEntity):
    """Fallback summary sensor for entries with zero discovered sub-accounts (e.g., empty inbox or manual)."""

    _attr_name = "Bills Count"
    _attr_native_unit_of_measurement = "bills"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:file-document-multiple-outline"

    def __init__(self, coordinator: RoBillsCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_bills_count"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="RO Bills",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> int:
        if self.coordinator.provider_key == "email_imap":
            return sum(1 for b in self.coordinator.ledger.state.bills.values() if b.source == "email")
        return sum(1 for b in self.coordinator.ledger.state.bills.values() if b.provider == self.coordinator.provider_key)
