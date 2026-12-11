"""Abstract base class for RO Bills provider connectors."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import ProviderSnapshot


class BaseProviderClient(ABC):
    """Base interface implemented by all provider connectors."""

    provider_key: str = "base"
    display_name: str = "Base"

    def __init__(
        self,
        *,
        session: Any,
        username: str,
        password: str,
        options: dict[str, Any] | None = None,
    ) -> None:
        self.session = session
        self.username = username
        self.password = password
        self.options: dict[str, Any] = dict(options or {})

    @abstractmethod
    async def async_validate(self) -> str:
        """Validate credentials/connectivity and return a unique account identifier."""

    @abstractmethod
    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        """Fetch accounts, bills, and readings as a normalized ProviderSnapshot."""

    async def async_close(self) -> None:
        """Optional cleanup hook."""
        return None
