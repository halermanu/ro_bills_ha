"""Manual / local-only provider placeholder for bills added via GUI or services."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..const import PROVIDER_MANUAL
from ..models import AccountSnapshot, ProviderSnapshot
from .base import BaseProviderClient


class ManualProviderClient(BaseProviderClient):
    """Local-only provider whose bills are managed directly in the HA ledger."""

    provider_key = PROVIDER_MANUAL
    display_name = "Manual Bills"

    async def async_validate(self) -> str:
        return self.username or "manual"

    async def async_fetch_snapshot(self) -> ProviderSnapshot:
        acc_id = self.username or "manual"
        return ProviderSnapshot(
            provider=self.provider_key,
            provider_name=self.display_name,
            accounts=[
                AccountSnapshot(
                    account_id=acc_id,
                    label=self.options.get("account_name") or "Manual & Custom Bills",
                    provider=self.provider_key,
                    provider_name=self.display_name,
                    category="other",
                )
            ],
            bills=[],
            metrics=[],
            fetched_at=datetime.now(tz=UTC).isoformat(),
        )
