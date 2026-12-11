"""DataUpdateCoordinator for RO Bills providers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_BENEFICIARY,
    CONF_DIGI_COOKIES,
    CONF_DUE_REMINDER_DAYS,
    CONF_ENTRY_TYPE,
    CONF_IBAN,
    CONF_NOTIFY_SERVICE,
    CONF_PASSWORD,
    CONF_PAYMENT_REF_TEMPLATE,
    CONF_PAYMENT_URL,
    CONF_PROVIDER,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_USERNAME,
    DEFAULT_DUE_REMINDER_DAYS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    ENTRY_TYPE_HUB,
    EVENT_BILL_DUE_SOON,
    EVENT_BILL_OVERDUE,
    EVENT_NEW_BILL,
    PROVIDER_DIGI,
    PROVIDER_MANUAL,
    SIGNAL_LEDGER_UPDATED,
)
from .exceptions import RoBillsAuthError, RoBillsConnectionError, RoBillsParseError, RoBillsReauthRequired
from .models import ProviderSnapshot
from .providers import create_provider_client
from .providers.digi import DigiProviderClient
from .storage import BillsLedgerStore

_LOGGER = logging.getLogger(__name__)


class RoBillsCoordinator(DataUpdateCoordinator[ProviderSnapshot]):
    """Coordinator managing polling, local ledger merge, and notifications."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        ledger: BillsLedgerStore,
    ) -> None:
        self.entry = entry
        self.ledger = ledger
        self.entry_type = str(entry.data.get(CONF_ENTRY_TYPE) or "")
        self.provider_key = str(entry.data.get(CONF_PROVIDER) or PROVIDER_MANUAL)

        merged_opts = {**entry.data, **entry.options}
        hours = int(merged_opts.get(CONF_SCAN_INTERVAL_HOURS) or DEFAULT_SCAN_INTERVAL_HOURS)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(hours=hours),
        )
        self.client = self._build_client(merged_opts)

    def _build_client(self, opts: dict[str, Any]) -> Any:
        if self.entry_type == ENTRY_TYPE_HUB:
            return None
        session = async_get_clientsession(self.hass)
        return create_provider_client(
            self.provider_key,
            session=session,
            username=str(opts.get(CONF_USERNAME) or ""),
            password=str(opts.get(CONF_PASSWORD) or ""),
            options=opts,
            hass=self.hass,
        )

    async def async_close(self) -> None:
        """Close underlying client resources if any."""
        if self.client is not None:
            await self.client.async_close()

    async def _async_sync_payment_profile_overrides(self) -> None:
        """Apply GUI-configured payment profile overrides from OptionsFlow."""
        if self.entry_type == ENTRY_TYPE_HUB:
            return
        merged = {**self.entry.data, **self.entry.options}
        overrides: dict[str, Any] = {}
        for key, target in (
            (CONF_IBAN, "iban"),
            (CONF_BENEFICIARY, "beneficiary"),
            (CONF_PAYMENT_URL, "payment_url"),
            (CONF_PAYMENT_REF_TEMPLATE, "reference_template"),
        ):
            if key in merged and merged.get(key) not in (None, ""):
                overrides[target] = merged[key]
        if overrides:
            try:
                await self.ledger.async_set_payment_profile(self.provider_key, overrides)
            except ValueError as err:
                _LOGGER.warning("Ignoring invalid payment profile override for %s: %s", self.provider_key, err)

    async def _async_update_data(self) -> ProviderSnapshot:
        """Fetch latest snapshot from provider and merge into local ledger."""
        await self.ledger.async_load()
        await self._async_sync_payment_profile_overrides()

        if self.entry_type == ENTRY_TYPE_HUB or self.client is None:
            return ProviderSnapshot(
                provider="hub",
                provider_name="RO Bills Hub",
                fetched_at=datetime.now(tz=UTC).isoformat(),
            )

        try:
            snapshot = await self.client.async_fetch_snapshot()
        except (RoBillsReauthRequired, RoBillsAuthError) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except (RoBillsConnectionError, RoBillsParseError) as err:
            raise UpdateFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed(f"Unexpected error updating {self.provider_key}: {err}") from err

        # Persist refreshed Digi cookies back into ConfigEntry if updated
        if isinstance(self.client, DigiProviderClient):
            refreshed = snapshot.extra.get("refreshed_cookies")
            if isinstance(refreshed, list) and refreshed:
                current_cookies = self.entry.data.get(CONF_DIGI_COOKIES)
                if refreshed != current_cookies:
                    new_data = dict(self.entry.data)
                    new_data[CONF_DIGI_COOKIES] = refreshed
                    self.hass.config_entries.async_update_entry(self.entry, data=new_data)

        new_bill_keys = await self.ledger.async_merge_snapshot(self.entry.entry_id, snapshot)
        await self._async_emit_notifications(new_bill_keys)
        async_dispatcher_send(self.hass, SIGNAL_LEDGER_UPDATED)
        return snapshot

    def _get_hub_settings(self) -> tuple[str | None, int]:
        """Read global notification service and due reminder days from Hub entry."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB:
                merged = {**entry.data, **entry.options}
                notify_svc = str(merged.get(CONF_NOTIFY_SERVICE) or "").strip() or None
                days = int(merged.get(CONF_DUE_REMINDER_DAYS) or DEFAULT_DUE_REMINDER_DAYS)
                return notify_svc, days
        return None, DEFAULT_DUE_REMINDER_DAYS

    async def _async_emit_notifications(self, new_bill_keys: list[str]) -> None:
        """Fire HA events and optional notifications for new, due-soon, and overdue bills."""
        notify_svc, reminder_days = self._get_hub_settings()
        today = date.today()
        changed_notified = False

        for bill_key in new_bill_keys:
            bill = self.ledger.state.bills.get(bill_key)
            if not bill:
                continue
            if bill.effective_status(today) in {"unpaid", "overdue"} and self.ledger.state.record_notified(bill_key, "new"):
                changed_notified = True
                payload = {
                    "bill_key": bill.bill_key,
                    "provider": bill.provider_name,
                    "title": bill.title,
                    "amount": bill.effective_remaining(),
                    "currency": bill.currency,
                    "due_date": bill.due_date.isoformat() if bill.due_date else None,
                }
                self.hass.bus.async_fire(EVENT_NEW_BILL, payload)
                await self._async_send_notify(
                    notify_svc,
                    title=f"Factură nouă: {bill.provider_name}",
                    message=(
                        f"{bill.title}: {bill.effective_remaining():.2f} {bill.currency}"
                        + (f" (scadență {bill.due_date.isoformat()})" if bill.due_date else "")
                    ),
                )

        for bill in self.ledger.state.bills.values():
            eff_status = bill.effective_status(today)
            if eff_status == "overdue" and self.ledger.state.record_notified(bill.bill_key, "overdue"):
                changed_notified = True
                self.hass.bus.async_fire(
                    EVENT_BILL_OVERDUE,
                    {
                        "bill_key": bill.bill_key,
                        "provider": bill.provider_name,
                        "amount": bill.effective_remaining(),
                        "currency": bill.currency,
                        "due_date": bill.due_date.isoformat() if bill.due_date else None,
                    },
                )
                await self._async_send_notify(
                    notify_svc,
                    title=f"Factură restantă: {bill.provider_name}",
                    message=f"{bill.title}: {bill.effective_remaining():.2f} {bill.currency} — scadența a fost depășită.",
                )
            elif eff_status == "unpaid" and bill.due_date:
                days_left = (bill.due_date - today).days
                if 0 <= days_left <= reminder_days and self.ledger.state.record_notified(bill.bill_key, "due_soon"):
                    changed_notified = True
                    self.hass.bus.async_fire(
                        EVENT_BILL_DUE_SOON,
                        {
                            "bill_key": bill.bill_key,
                            "provider": bill.provider_name,
                            "amount": bill.effective_remaining(),
                            "currency": bill.currency,
                            "due_date": bill.due_date.isoformat(),
                            "days_left": days_left,
                        },
                    )
                    await self._async_send_notify(
                        notify_svc,
                        title=f"Scadență apropiată: {bill.provider_name}",
                        message=f"{bill.title}: {bill.effective_remaining():.2f} {bill.currency} (în {days_left} zile).",
                    )

        if changed_notified:
            await self.ledger.async_save()

    async def _async_send_notify(self, notify_service: str | None, *, title: str, message: str) -> None:
        if not notify_service:
            return
        if "." in notify_service:
            domain, service = notify_service.split(".", 1)
        else:
            domain, service = "notify", notify_service
        if not self.hass.services.has_service(domain, service):
            return
        try:
            await self.hass.services.async_call(
                domain,
                service,
                {"title": title, "message": message},
                blocking=False,
            )
        except Exception:  # pragma: no cover - defensive
            _LOGGER.debug("Failed sending notification via %s.%s", domain, service, exc_info=True)
