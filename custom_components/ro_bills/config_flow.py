"""GUI ConfigFlow, ReauthFlow, and OptionsFlow for RO Bills."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ACCOUNT_NAME,
    CONF_BENEFICIARY,
    CONF_DIGI_ACCOUNT_ID,
    CONF_DIGI_ACCOUNT_LABEL,
    CONF_DIGI_COOKIES,
    CONF_DIGI_HISTORY_LIMIT,
    CONF_DUE_REMINDER_DAYS,
    CONF_ENABLE_PAGO_SHORTCUT,
    CONF_ENTRY_TYPE,
    CONF_HIDRO_VERIFY_SSL,
    CONF_IBAN,
    CONF_IMAP_FOLDER,
    CONF_IMAP_HOST,
    CONF_IMAP_LOOKBACK_DAYS,
    CONF_IMAP_PORT,
    CONF_IMAP_PRESET,
    CONF_IMAP_PROVIDERS,
    CONF_NOTIFY_SERVICE,
    CONF_ORANGE_APP_VERSION,
    CONF_ORANGE_CLIENT_ID,
    CONF_ORANGE_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_PAYMENT_REF_TEMPLATE,
    CONF_PAYMENT_URL,
    CONF_PROVIDER,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_USERNAME,
    DEFAULT_DIGI_HISTORY_LIMIT,
    DEFAULT_DUE_REMINDER_DAYS,
    DEFAULT_IMAP_FOLDER,
    DEFAULT_IMAP_LOOKBACK_DAYS,
    DEFAULT_IMAP_PORT,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DIRECT_PROVIDERS,
    DOMAIN,
    EMAIL_SUPPORTED_PROVIDERS,
    ENTRY_TYPE_DIRECT,
    ENTRY_TYPE_EMAIL,
    ENTRY_TYPE_HUB,
    ENTRY_TYPE_MANUAL,
    IMAP_PRESETS,
    MAX_DIGI_HISTORY_LIMIT,
    MAX_IMAP_LOOKBACK_DAYS,
    MAX_SCAN_INTERVAL_HOURS,
    MIN_DIGI_HISTORY_LIMIT,
    MIN_IMAP_LOOKBACK_DAYS,
    MIN_SCAN_INTERVAL_HOURS,
    PROVIDER_ALLIANZ,
    PROVIDER_CUSTOM_EMAIL,
    PROVIDER_DIGI,
    PROVIDER_EMAIL_IMAP,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_HUB,
    PROVIDER_MANUAL,
    PROVIDER_NN,
    PROVIDER_ORANGE,
    PROVIDER_RETIM,
    PROVIDER_VODAFONE,
)
from .exceptions import (
    RoBillsAccountSelectionRequired,
    RoBillsAuthError,
    RoBillsConnectionError,
    RoBillsParseError,
    RoBillsTwoFactorRequired,
)
from .payment import validate_iban
from .providers import PROVIDER_REGISTRY, create_provider_client
from .providers.digi import AddressOption, DigiApiClient, TwoFactorContext

PROVIDER_LABELS = {
    PROVIDER_HIDROELECTRICA: "Hidroelectrica",
    PROVIDER_ORANGE: "Orange România",
    PROVIDER_DIGI: "Digi România",
    PROVIDER_RETIM: "RETIM",
    PROVIDER_VODAFONE: "Vodafone România",
    PROVIDER_NN: "NN Asigurări / Pensii",
    PROVIDER_ALLIANZ: "Allianz-Țiriac",
    PROVIDER_CUSTOM_EMAIL: "Custom Email Bills",
}


class RoBillsConfigFlow(ConfigFlow, domain=DOMAIN):
    """GUI setup wizard for RO Bills."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending_data: dict[str, Any] = {}
        self._digi_client: DigiApiClient | None = None
        self._digi_2fa_ctx: TwoFactorContext | None = None
        self._digi_addresses: list[AddressOption] = []
        self._digi_selected_method: str | None = None
        self._reauth_entry: ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the OptionsFlow handler."""
        return RoBillsOptionsFlow(config_entry)

    async def _async_cleanup_digi(self) -> None:
        if self._digi_client is not None:
            await self._digi_client.close()
            self._digi_client = None

    def _has_hub_entry(self) -> bool:
        return any(
            entry.data.get(CONF_ENTRY_TYPE) == ENTRY_TYPE_HUB
            for entry in self._async_current_entries()
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Entry point menu allowing user to add Hub, Direct Provider, Email IMAP, or Manual."""
        menu_options = []
        if not self._has_hub_entry():
            menu_options.append("hub")
        menu_options.extend(["direct_provider", "email_imap", "manual_provider"])
        return self.async_show_menu(step_id="user", menu_options=menu_options)

    async def async_step_hub(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure the global RO Bills Hub (notifications, reminder lead days, Pago shortcut)."""
        if self._has_hub_entry():
            return self.async_abort(reason="hub_already_configured")

        if user_input is not None:
            await self.async_set_unique_id(f"{DOMAIN}_hub")
            self._abort_if_unique_id_configured()
            data = {
                CONF_ENTRY_TYPE: ENTRY_TYPE_HUB,
                CONF_PROVIDER: PROVIDER_HUB,
                CONF_NOTIFY_SERVICE: str(user_input.get(CONF_NOTIFY_SERVICE) or "").strip(),
                CONF_DUE_REMINDER_DAYS: int(user_input.get(CONF_DUE_REMINDER_DAYS, DEFAULT_DUE_REMINDER_DAYS)),
                CONF_ENABLE_PAGO_SHORTCUT: bool(user_input.get(CONF_ENABLE_PAGO_SHORTCUT, True)),
            }
            return self.async_create_entry(title="RO Bills Hub", data=data)

        schema = vol.Schema(
            {
                vol.Optional(CONF_NOTIFY_SERVICE, default="persistent_notification.create"): str,
                vol.Optional(CONF_DUE_REMINDER_DAYS, default=DEFAULT_DUE_REMINDER_DAYS): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=30)
                ),
                vol.Optional(CONF_ENABLE_PAGO_SHORTCUT, default=True): bool,
            }
        )
        return self.async_show_form(step_id="hub", data_schema=schema)

    async def async_step_direct_provider(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure Hidroelectrica, Orange, Digi, or RETIM."""
        errors: dict[str, str] = {}
        if user_input is not None:
            provider = str(user_input[CONF_PROVIDER])
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            scan_hours = int(user_input.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS))
            account_name = str(user_input.get(CONF_ACCOUNT_NAME) or "").strip()

            base_data: dict[str, Any] = {
                CONF_ENTRY_TYPE: ENTRY_TYPE_DIRECT,
                CONF_PROVIDER: provider,
                CONF_USERNAME: username,
                CONF_PASSWORD: password,
                CONF_ACCOUNT_NAME: account_name,
                CONF_SCAN_INTERVAL_HOURS: scan_hours,
            }
            if provider == PROVIDER_HIDROELECTRICA:
                base_data[CONF_HIDRO_VERIFY_SSL] = bool(user_input.get(CONF_HIDRO_VERIFY_SSL, False))

            if provider == PROVIDER_DIGI:
                self._pending_data = base_data
                return await self._async_start_digi_login(username, password)

            session = async_get_clientsession(self.hass)
            client = create_provider_client(
                provider,
                session=session,
                username=username,
                password=password,
                options=base_data,
                hass=self.hass,
            )
            try:
                uid = await client.async_validate()
            except RoBillsAuthError:
                errors["base"] = "invalid_auth"
            except RoBillsConnectionError:
                errors["base"] = "cannot_connect"
            except RoBillsParseError:
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(f"{provider}:{uid.lower()}")
                self._abort_if_unique_id_configured()
                disp = PROVIDER_REGISTRY[provider].display_name
                title = f"{disp} ({account_name or username})"
                return self.async_create_entry(title=title, data=base_data)

        provider_options = [
            SelectOptionDict(value=p, label=PROVIDER_LABELS[p]) for p in DIRECT_PROVIDERS
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_PROVIDER, default=PROVIDER_HIDROELECTRICA): SelectSelector(
                    SelectSelectorConfig(options=provider_options, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_ACCOUNT_NAME, default=""): str,
                vol.Optional(CONF_SCAN_INTERVAL_HOURS, default=DEFAULT_SCAN_INTERVAL_HOURS): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_HOURS, max=MAX_SCAN_INTERVAL_HOURS)
                ),
                vol.Optional(CONF_HIDRO_VERIFY_SSL, default=False): bool,
            }
        )
        return self.async_show_form(step_id="direct_provider", data_schema=schema, errors=errors)

    async def _async_start_digi_login(self, email: str, password: str) -> ConfigFlowResult:
        await self._async_cleanup_digi()
        session = async_get_clientsession(self.hass)
        self._digi_client = DigiApiClient(session)
        try:
            final_url, html = await self._digi_client.begin_login(email, password)
        except RoBillsAuthError:
            await self._async_cleanup_digi()
            return self.async_show_form(
                step_id="direct_provider",
                data_schema=self._direct_provider_fallback_schema(PROVIDER_DIGI, email),
                errors={"base": "invalid_auth"},
            )
        except RoBillsConnectionError:
            await self._async_cleanup_digi()
            return self.async_show_form(
                step_id="direct_provider",
                data_schema=self._direct_provider_fallback_schema(PROVIDER_DIGI, email),
                errors={"base": "cannot_connect"},
            )

        if "/auth/2fa" in final_url:
            try:
                self._digi_2fa_ctx = await self._digi_client.get_2fa_context(html)
            except RoBillsTwoFactorRequired:
                await self._async_cleanup_digi()
                return self.async_abort(reason="digi_2fa_unavailable")
            return await self.async_step_digi_2fa_method()

        if "/auth/address-select" in final_url:
            self._digi_addresses = await self._digi_client.get_address_options(html)
            if self._digi_addresses:
                return await self.async_step_digi_address()

        return await self._async_finish_digi_flow()

    def _direct_provider_fallback_schema(self, provider: str, username: str) -> vol.Schema:
        provider_options = [SelectOptionDict(value=p, label=PROVIDER_LABELS[p]) for p in DIRECT_PROVIDERS]
        return vol.Schema(
            {
                vol.Required(CONF_PROVIDER, default=provider): SelectSelector(
                    SelectSelectorConfig(options=provider_options, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Required(CONF_USERNAME, default=username): str,
                vol.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Optional(CONF_ACCOUNT_NAME, default=self._pending_data.get(CONF_ACCOUNT_NAME, "")): str,
                vol.Optional(CONF_SCAN_INTERVAL_HOURS, default=DEFAULT_SCAN_INTERVAL_HOURS): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_HOURS, max=MAX_SCAN_INTERVAL_HOURS)
                ),
            }
        )

    async def async_step_digi_2fa_method(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let user choose Digi 2FA channel (SMS / Email) and trigger code."""
        assert self._digi_client is not None and self._digi_2fa_ctx is not None
        errors: dict[str, str] = {}
        methods = self._digi_2fa_ctx.methods

        if user_input is not None:
            selection = str(user_input["method_target"])
            if ":" in selection:
                method, target = selection.split(":", 1)
            else:
                method, target = selection, None
            try:
                await self._digi_client.send_2fa_code(self._digi_2fa_ctx, method, target or None)
            except RoBillsTwoFactorRequired:
                errors["base"] = "digi_2fa_send_failed"
            else:
                self._digi_selected_method = method
                return await self.async_step_digi_2fa_code()

        options: list[SelectOptionDict] = []
        if "sms" in methods:
            sms_opts = methods["sms"].get("target_options") or []
            if sms_opts:
                for opt in sms_opts:
                    options.append(SelectOptionDict(value=f"sms:{opt['value']}", label=f"SMS: {opt['label']}"))
            else:
                options.append(SelectOptionDict(value="sms:", label="SMS"))
        if "email" in methods:
            options.append(SelectOptionDict(value="email:", label="Email"))

        schema = vol.Schema(
            {
                vol.Required("method_target", default=options[0]["value"] if options else "sms:"): SelectSelector(
                    SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
                )
            }
        )
        return self.async_show_form(step_id="digi_2fa_method", data_schema=schema, errors=errors)

    async def async_step_digi_2fa_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Verify 6-digit Digi 2FA code."""
        assert self._digi_client is not None and self._digi_2fa_ctx is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            code = str(user_input["code"]).strip()
            method = self._digi_selected_method or next(iter(self._digi_2fa_ctx.methods))
            try:
                final_url, html = await self._digi_client.validate_2fa_code(self._digi_2fa_ctx, method, code)
            except RoBillsTwoFactorRequired:
                errors["base"] = "invalid_2fa_code"
            except RoBillsConnectionError:
                errors["base"] = "cannot_connect"
            else:
                if "/auth/address-select" in final_url or "address-" in html:
                    self._digi_addresses = await self._digi_client.get_address_options(html)
                    if len(self._digi_addresses) > 1 and any(a.value for a in self._digi_addresses):
                        return await self.async_step_digi_address()
                return await self._async_finish_digi_flow()

        schema = vol.Schema({vol.Required("code"): str})
        return self.async_show_form(step_id="digi_2fa_code", data_schema=schema, errors=errors)

    async def async_step_digi_address(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Select Digi billing address if multiple addresses exist."""
        assert self._digi_client is not None
        errors: dict[str, str] = {}
        selectable = [a for a in self._digi_addresses if a.value]

        if not selectable:
            return await self._async_finish_digi_flow()

        if user_input is not None:
            addr_id = str(user_input["address_id"])
            try:
                await self._digi_client.confirm_address(addr_id)
            except RoBillsAccountSelectionRequired:
                errors["base"] = "cannot_connect"
            else:
                chosen = next((a for a in selectable if a.value == addr_id), None)
                self._pending_data[CONF_DIGI_ACCOUNT_ID] = addr_id
                self._pending_data[CONF_DIGI_ACCOUNT_LABEL] = chosen.label if chosen else addr_id
                return await self._async_finish_digi_flow()

        options = [SelectOptionDict(value=a.value, label=a.label) for a in selectable]
        schema = vol.Schema(
            {
                vol.Required("address_id", default=options[0]["value"]): SelectSelector(
                    SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
                )
            }
        )
        return self.async_show_form(step_id="digi_address", data_schema=schema, errors=errors)

    async def _async_finish_digi_flow(self) -> ConfigFlowResult:
        assert self._digi_client is not None
        cookies = self._digi_client.export_cookies()
        await self._async_cleanup_digi()

        data = dict(self._pending_data)
        data[CONF_DIGI_COOKIES] = cookies
        data.setdefault(CONF_DIGI_HISTORY_LIMIT, DEFAULT_DIGI_HISTORY_LIMIT)

        if self._reauth_entry is not None:
            entry = self._reauth_entry
            self._reauth_entry = None
            return self.async_update_reload_and_abort(entry, data_updates=data)

        username = str(data.get(CONF_USERNAME) or "")
        addr_id = str(data.get(CONF_DIGI_ACCOUNT_ID) or username).lower()
        await self.async_set_unique_id(f"{PROVIDER_DIGI}:{username.lower()}:{addr_id}")
        self._abort_if_unique_id_configured()
        label = data.get(CONF_ACCOUNT_NAME) or data.get(CONF_DIGI_ACCOUNT_LABEL) or username
        return self.async_create_entry(title=f"Digi ({label})", data=data)

    async def async_step_email_imap(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure IMAP email invoice collector (Vodafone, NN, Allianz-Țiriac, etc.)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            preset = str(user_input.get(CONF_IMAP_PRESET) or "gmail")
            preset_info = IMAP_PRESETS.get(preset, {})
            host = str(user_input.get(CONF_IMAP_HOST) or preset_info.get("host") or "").strip()
            port = int(user_input.get(CONF_IMAP_PORT) or preset_info.get("port") or DEFAULT_IMAP_PORT)
            username = str(user_input[CONF_USERNAME]).strip()
            password = str(user_input[CONF_PASSWORD])
            folder = str(user_input.get(CONF_IMAP_FOLDER) or DEFAULT_IMAP_FOLDER).strip()
            lookback = int(user_input.get(CONF_IMAP_LOOKBACK_DAYS) or DEFAULT_IMAP_LOOKBACK_DAYS)
            providers = list(user_input.get(CONF_IMAP_PROVIDERS) or [PROVIDER_VODAFONE, PROVIDER_NN, PROVIDER_ALLIANZ])
            scan_hours = int(user_input.get(CONF_SCAN_INTERVAL_HOURS) or DEFAULT_SCAN_INTERVAL_HOURS)

            if not host:
                errors[CONF_IMAP_HOST] = "imap_host_required"
            else:
                data = {
                    CONF_ENTRY_TYPE: ENTRY_TYPE_EMAIL,
                    CONF_PROVIDER: PROVIDER_EMAIL_IMAP,
                    CONF_IMAP_PRESET: preset,
                    CONF_IMAP_HOST: host,
                    CONF_IMAP_PORT: port,
                    CONF_USERNAME: username,
                    CONF_PASSWORD: password,
                    CONF_IMAP_FOLDER: folder,
                    CONF_IMAP_LOOKBACK_DAYS: lookback,
                    CONF_IMAP_PROVIDERS: providers,
                    CONF_SCAN_INTERVAL_HOURS: scan_hours,
                }
                client = create_provider_client(
                    PROVIDER_EMAIL_IMAP,
                    session=async_get_clientsession(self.hass),
                    username=username,
                    password=password,
                    options=data,
                    hass=self.hass,
                )
                try:
                    uid = await client.async_validate()
                except RoBillsAuthError:
                    errors["base"] = "invalid_auth"
                except RoBillsConnectionError:
                    errors["base"] = "cannot_connect"
                else:
                    await self.async_set_unique_id(f"{PROVIDER_EMAIL_IMAP}:{uid.lower()}:{folder.lower()}")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=f"Email Bills ({username})", data=data)

        preset_options = [
            SelectOptionDict(value=k, label=str(v["label"])) for k, v in IMAP_PRESETS.items()
        ]
        email_prov_options = [
            SelectOptionDict(value=p, label=PROVIDER_LABELS[p]) for p in EMAIL_SUPPORTED_PROVIDERS
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_IMAP_PRESET, default="gmail"): SelectSelector(
                    SelectSelectorConfig(options=preset_options, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Optional(CONF_IMAP_HOST, default="imap.gmail.com"): str,
                vol.Optional(CONF_IMAP_PORT, default=DEFAULT_IMAP_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Optional(CONF_IMAP_FOLDER, default=DEFAULT_IMAP_FOLDER): str,
                vol.Optional(CONF_IMAP_LOOKBACK_DAYS, default=DEFAULT_IMAP_LOOKBACK_DAYS): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_IMAP_LOOKBACK_DAYS, max=MAX_IMAP_LOOKBACK_DAYS)
                ),
                vol.Required(
                    CONF_IMAP_PROVIDERS,
                    default=[PROVIDER_VODAFONE, PROVIDER_NN, PROVIDER_ALLIANZ],
                ): SelectSelector(
                    SelectSelectorConfig(options=email_prov_options, multiple=True, mode=SelectSelectorMode.LIST)
                ),
                vol.Optional(CONF_SCAN_INTERVAL_HOURS, default=DEFAULT_SCAN_INTERVAL_HOURS): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_HOURS, max=MAX_SCAN_INTERVAL_HOURS)
                ),
            }
        )
        return self.async_show_form(step_id="email_imap", data_schema=schema, errors=errors)

    async def async_step_manual_provider(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Create a manual/local bills entry."""
        if user_input is not None:
            name = str(user_input.get(CONF_ACCOUNT_NAME) or "Manual Bills").strip()
            await self.async_set_unique_id(f"{PROVIDER_MANUAL}:{name.lower()}")
            self._abort_if_unique_id_configured()
            data = {
                CONF_ENTRY_TYPE: ENTRY_TYPE_MANUAL,
                CONF_PROVIDER: PROVIDER_MANUAL,
                CONF_ACCOUNT_NAME: name,
                CONF_USERNAME: name.lower().replace(" ", "_"),
                CONF_PASSWORD: "",
            }
            return self.async_create_entry(title=name, data=data)

        schema = vol.Schema({vol.Required(CONF_ACCOUNT_NAME, default="Manual & Custom Bills"): str})
        return self.async_show_form(step_id="manual_provider", data_schema=schema)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Handle re-authentication initiated by Home Assistant."""
        entry_id = self.context.get("entry_id")
        self._reauth_entry = self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Confirm credentials (and Digi 2FA if applicable) for re-authentication."""
        entry = self._reauth_entry
        if entry is None:
            return self.async_abort(reason="reauth_entry_missing")

        errors: dict[str, str] = {}
        provider = str(entry.data.get(CONF_PROVIDER) or "")
        current_user = str(entry.data.get(CONF_USERNAME) or "")

        if user_input is not None:
            username = str(user_input.get(CONF_USERNAME) or current_user).strip()
            password = str(user_input[CONF_PASSWORD])

            if provider == PROVIDER_DIGI:
                self._pending_data = {**entry.data, CONF_USERNAME: username, CONF_PASSWORD: password}
                return await self._async_start_digi_login(username, password)

            client = create_provider_client(
                provider,
                session=async_get_clientsession(self.hass),
                username=username,
                password=password,
                options={**entry.data, **entry.options},
                hass=self.hass,
            )
            try:
                await client.async_validate()
            except RoBillsAuthError:
                errors["base"] = "invalid_auth"
            except RoBillsConnectionError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_USERNAME: username, CONF_PASSWORD: password},
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME, default=current_user): str,
                vol.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }
        )
        return self.async_show_form(step_id="reauth_confirm", data_schema=schema, errors=errors)


class RoBillsOptionsFlow(OptionsFlow):
    """GUI options editor for all entry types (Hub, Direct, IMAP, Manual)."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Route to the matching GUI options form."""
        entry_type = str(self._entry.data.get(CONF_ENTRY_TYPE) or "")
        if entry_type == ENTRY_TYPE_HUB:
            return await self._async_hub_options(user_input)
        if entry_type == ENTRY_TYPE_EMAIL:
            return await self._async_email_options(user_input)
        if entry_type == ENTRY_TYPE_MANUAL:
            return await self._async_manual_options(user_input)
        return await self._async_direct_options(user_input)

    async def _async_hub_options(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        merged = {**self._entry.data, **self._entry.options}
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    CONF_NOTIFY_SERVICE: str(user_input.get(CONF_NOTIFY_SERVICE) or "").strip(),
                    CONF_DUE_REMINDER_DAYS: int(user_input.get(CONF_DUE_REMINDER_DAYS, DEFAULT_DUE_REMINDER_DAYS)),
                    CONF_ENABLE_PAGO_SHORTCUT: bool(user_input.get(CONF_ENABLE_PAGO_SHORTCUT, True)),
                },
            )
        schema = vol.Schema(
            {
                vol.Optional(CONF_NOTIFY_SERVICE, default=str(merged.get(CONF_NOTIFY_SERVICE) or "")): str,
                vol.Optional(
                    CONF_DUE_REMINDER_DAYS,
                    default=int(merged.get(CONF_DUE_REMINDER_DAYS) or DEFAULT_DUE_REMINDER_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=30)),
                vol.Optional(CONF_ENABLE_PAGO_SHORTCUT, default=bool(merged.get(CONF_ENABLE_PAGO_SHORTCUT, True))): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def _async_direct_options(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        merged = {**self._entry.data, **self._entry.options}
        provider = str(self._entry.data.get(CONF_PROVIDER) or "")

        if user_input is not None:
            raw_iban = str(user_input.get(CONF_IBAN) or "").strip()
            if raw_iban and not validate_iban(raw_iban):
                errors[CONF_IBAN] = "invalid_iban"
            else:
                new_opts = dict(self._entry.options)
                new_opts[CONF_SCAN_INTERVAL_HOURS] = int(
                    user_input.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS)
                )
                new_opts[CONF_IBAN] = validate_iban(raw_iban) or ""
                new_opts[CONF_BENEFICIARY] = str(user_input.get(CONF_BENEFICIARY) or "").strip()
                new_opts[CONF_PAYMENT_URL] = str(user_input.get(CONF_PAYMENT_URL) or "").strip()
                new_opts[CONF_PAYMENT_REF_TEMPLATE] = str(user_input.get(CONF_PAYMENT_REF_TEMPLATE) or "").strip()

                if provider == PROVIDER_HIDROELECTRICA:
                    new_opts[CONF_HIDRO_VERIFY_SSL] = bool(user_input.get(CONF_HIDRO_VERIFY_SSL, False))
                elif provider == PROVIDER_DIGI:
                    new_opts[CONF_DIGI_HISTORY_LIMIT] = int(
                        user_input.get(CONF_DIGI_HISTORY_LIMIT, DEFAULT_DIGI_HISTORY_LIMIT)
                    )
                elif provider == PROVIDER_ORANGE:
                    new_opts[CONF_ORANGE_CLIENT_ID] = str(user_input.get(CONF_ORANGE_CLIENT_ID) or "").strip()
                    new_opts[CONF_ORANGE_CLIENT_SECRET] = str(user_input.get(CONF_ORANGE_CLIENT_SECRET) or "").strip()
                    new_opts[CONF_ORANGE_APP_VERSION] = str(user_input.get(CONF_ORANGE_APP_VERSION) or "").strip()

                # Allow updating password in-place via GUI
                if user_input.get(CONF_PASSWORD):
                    new_data = dict(self._entry.data)
                    new_data[CONF_PASSWORD] = str(user_input[CONF_PASSWORD])
                    self.hass.config_entries.async_update_entry(self._entry, data=new_data)

                return self.async_create_entry(title="", data=new_opts)

        fields: dict[Any, Any] = {
            vol.Optional(
                CONF_SCAN_INTERVAL_HOURS,
                default=int(merged.get(CONF_SCAN_INTERVAL_HOURS) or DEFAULT_SCAN_INTERVAL_HOURS),
            ): vol.All(vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_HOURS, max=MAX_SCAN_INTERVAL_HOURS)),
            vol.Optional(CONF_PASSWORD, default=""): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            vol.Optional(CONF_IBAN, default=str(merged.get(CONF_IBAN) or "")): str,
            vol.Optional(CONF_BENEFICIARY, default=str(merged.get(CONF_BENEFICIARY) or "")): str,
            vol.Optional(CONF_PAYMENT_URL, default=str(merged.get(CONF_PAYMENT_URL) or "")): str,
            vol.Optional(CONF_PAYMENT_REF_TEMPLATE, default=str(merged.get(CONF_PAYMENT_REF_TEMPLATE) or "")): str,
        }
        if provider == PROVIDER_HIDROELECTRICA:
            fields[vol.Optional(CONF_HIDRO_VERIFY_SSL, default=bool(merged.get(CONF_HIDRO_VERIFY_SSL, False)))] = bool
        elif provider == PROVIDER_DIGI:
            fields[
                vol.Optional(
                    CONF_DIGI_HISTORY_LIMIT,
                    default=int(merged.get(CONF_DIGI_HISTORY_LIMIT) or DEFAULT_DIGI_HISTORY_LIMIT),
                )
            ] = vol.All(vol.Coerce(int), vol.Range(min=MIN_DIGI_HISTORY_LIMIT, max=MAX_DIGI_HISTORY_LIMIT))
        elif provider == PROVIDER_ORANGE:
            fields[vol.Optional(CONF_ORANGE_CLIENT_ID, default=str(merged.get(CONF_ORANGE_CLIENT_ID) or ""))] = str
            fields[vol.Optional(CONF_ORANGE_CLIENT_SECRET, default=str(merged.get(CONF_ORANGE_CLIENT_SECRET) or ""))] = str
            fields[vol.Optional(CONF_ORANGE_APP_VERSION, default=str(merged.get(CONF_ORANGE_APP_VERSION) or ""))] = str

        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields), errors=errors)

    async def _async_email_options(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        merged = {**self._entry.data, **self._entry.options}
        if user_input is not None:
            new_opts = {
                CONF_IMAP_HOST: str(user_input.get(CONF_IMAP_HOST) or merged.get(CONF_IMAP_HOST) or "").strip(),
                CONF_IMAP_PORT: int(user_input.get(CONF_IMAP_PORT) or DEFAULT_IMAP_PORT),
                CONF_IMAP_FOLDER: str(user_input.get(CONF_IMAP_FOLDER) or DEFAULT_IMAP_FOLDER).strip(),
                CONF_IMAP_LOOKBACK_DAYS: int(
                    user_input.get(CONF_IMAP_LOOKBACK_DAYS) or DEFAULT_IMAP_LOOKBACK_DAYS
                ),
                CONF_IMAP_PROVIDERS: list(
                    user_input.get(CONF_IMAP_PROVIDERS) or [PROVIDER_VODAFONE, PROVIDER_NN, PROVIDER_ALLIANZ]
                ),
                CONF_SCAN_INTERVAL_HOURS: int(
                    user_input.get(CONF_SCAN_INTERVAL_HOURS) or DEFAULT_SCAN_INTERVAL_HOURS
                ),
            }
            if user_input.get(CONF_PASSWORD):
                new_data = dict(self._entry.data)
                new_data[CONF_PASSWORD] = str(user_input[CONF_PASSWORD])
                self.hass.config_entries.async_update_entry(self._entry, data=new_data)
            return self.async_create_entry(title="", data=new_opts)

        email_prov_options = [
            SelectOptionDict(value=p, label=PROVIDER_LABELS[p]) for p in EMAIL_SUPPORTED_PROVIDERS
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_IMAP_HOST, default=str(merged.get(CONF_IMAP_HOST) or "imap.gmail.com")): str,
                vol.Required(CONF_IMAP_PORT, default=int(merged.get(CONF_IMAP_PORT) or DEFAULT_IMAP_PORT)): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Optional(CONF_PASSWORD, default=""): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                vol.Required(CONF_IMAP_FOLDER, default=str(merged.get(CONF_IMAP_FOLDER) or DEFAULT_IMAP_FOLDER)): str,
                vol.Required(
                    CONF_IMAP_LOOKBACK_DAYS,
                    default=int(merged.get(CONF_IMAP_LOOKBACK_DAYS) or DEFAULT_IMAP_LOOKBACK_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_IMAP_LOOKBACK_DAYS, max=MAX_IMAP_LOOKBACK_DAYS)),
                vol.Required(
                    CONF_IMAP_PROVIDERS,
                    default=list(merged.get(CONF_IMAP_PROVIDERS) or [PROVIDER_VODAFONE, PROVIDER_NN, PROVIDER_ALLIANZ]),
                ): SelectSelector(
                    SelectSelectorConfig(options=email_prov_options, multiple=True, mode=SelectSelectorMode.LIST)
                ),
                vol.Required(
                    CONF_SCAN_INTERVAL_HOURS,
                    default=int(merged.get(CONF_SCAN_INTERVAL_HOURS) or DEFAULT_SCAN_INTERVAL_HOURS),
                ): vol.All(vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL_HOURS, max=MAX_SCAN_INTERVAL_HOURS)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def _async_manual_options(self, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        merged = {**self._entry.data, **self._entry.options}
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={CONF_ACCOUNT_NAME: str(user_input.get(CONF_ACCOUNT_NAME) or "Manual Bills").strip()},
            )
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ACCOUNT_NAME,
                    default=str(merged.get(CONF_ACCOUNT_NAME) or "Manual & Custom Bills"),
                ): str
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
