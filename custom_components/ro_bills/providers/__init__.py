"""Provider registry and factory for RO Bills."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..const import (
    PROVIDER_ALLIANZ,
    PROVIDER_CUSTOM_EMAIL,
    PROVIDER_DIGI,
    PROVIDER_EMAIL_IMAP,
    PROVIDER_HIDROELECTRICA,
    PROVIDER_MANUAL,
    PROVIDER_NN,
    PROVIDER_ORANGE,
    PROVIDER_RETIM,
    PROVIDER_VODAFONE,
)
from .base import BaseProviderClient
from .digi import DigiProviderClient
from .email_imap import ImapEmailProviderClient
from .hidroelectrica import HidroelectricaProviderClient
from .manual import ManualProviderClient
from .orange import OrangeProviderClient
from .retim import RetimProviderClient


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    """Metadata describing a supported provider."""

    key: str
    display_name: str
    mode: str  # "direct" | "email" | "manual"
    category: str
    supports_2fa: bool = False
    supports_meter_reading: bool = False
    client_cls: type[BaseProviderClient] | None = None


PROVIDER_REGISTRY: dict[str, ProviderInfo] = {
    PROVIDER_HIDROELECTRICA: ProviderInfo(
        key=PROVIDER_HIDROELECTRICA,
        display_name="Hidroelectrica",
        mode="direct",
        category="electricity",
        supports_meter_reading=True,
        client_cls=HidroelectricaProviderClient,
    ),
    PROVIDER_ORANGE: ProviderInfo(
        key=PROVIDER_ORANGE,
        display_name="Orange România",
        mode="direct",
        category="telecom",
        client_cls=OrangeProviderClient,
    ),
    PROVIDER_DIGI: ProviderInfo(
        key=PROVIDER_DIGI,
        display_name="Digi România",
        mode="direct",
        category="telecom",
        supports_2fa=True,
        client_cls=DigiProviderClient,
    ),
    PROVIDER_RETIM: ProviderInfo(
        key=PROVIDER_RETIM,
        display_name="RETIM",
        mode="direct",
        category="waste",
        client_cls=RetimProviderClient,
    ),
    PROVIDER_VODAFONE: ProviderInfo(
        key=PROVIDER_VODAFONE,
        display_name="Vodafone România",
        mode="email",
        category="telecom",
    ),
    PROVIDER_NN: ProviderInfo(
        key=PROVIDER_NN,
        display_name="NN Asigurări / Pensii",
        mode="email",
        category="insurance",
    ),
    PROVIDER_ALLIANZ: ProviderInfo(
        key=PROVIDER_ALLIANZ,
        display_name="Allianz-Țiriac",
        mode="email",
        category="insurance",
    ),
    PROVIDER_CUSTOM_EMAIL: ProviderInfo(
        key=PROVIDER_CUSTOM_EMAIL,
        display_name="Custom Email Provider",
        mode="email",
        category="other",
    ),
    PROVIDER_EMAIL_IMAP: ProviderInfo(
        key=PROVIDER_EMAIL_IMAP,
        display_name="Email Invoices (IMAP)",
        mode="email",
        category="multi",
        client_cls=ImapEmailProviderClient,
    ),
    PROVIDER_MANUAL: ProviderInfo(
        key=PROVIDER_MANUAL,
        display_name="Manual / Other Bill",
        mode="manual",
        category="other",
        client_cls=ManualProviderClient,
    ),
}


def create_provider_client(
    provider_key: str,
    *,
    session: Any,
    username: str,
    password: str,
    options: dict[str, Any] | None = None,
    hass: Any = None,
) -> BaseProviderClient:
    """Instantiate the appropriate provider connector."""
    info = PROVIDER_REGISTRY.get(provider_key)
    if info is None or info.client_cls is None:
        raise ValueError(f"Unsupported direct/collector provider: {provider_key}")
    if info.client_cls is ImapEmailProviderClient:
        return ImapEmailProviderClient(
            session=session,
            username=username,
            password=password,
            options=options,
            hass=hass,
        )
    return info.client_cls(
        session=session,
        username=username,
        password=password,
        options=options,
    )
