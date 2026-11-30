"""Fail-closed MyFundedPerps environment and account identity configuration."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

MARKET_STREAM_URL = "wss://api-stream.myfundedperpetuals.com/v1/market-data"

_ENDPOINTS = {
    "live": (
        "https://developers.myfundedperpetuals.com",
        "wss://account-stream.myfundedperpetuals.com/v1/stream",
        "fp_live_",
    ),
    "test": (
        "https://sandbox.myfundedperpetuals.com",
        "wss://account-stream.myfundedperpetuals.com/v1/sandbox/stream",
        "fp_test_",
    ),
}


class Environment(str, Enum):
    LIVE = "live"
    TEST = "test"


@dataclass(frozen=True)
class MyFundedPerpetualsConfig:
    """Explicit environment, credential and account identity. No ambient fallback."""

    environment: Environment
    api_key: str = field(repr=False)
    account_id: str

    def __post_init__(self) -> None:
        environment = Environment(self.environment)
        object.__setattr__(self, "environment", environment)
        prefix = _ENDPOINTS[environment.value][2]
        if not self.api_key.startswith(prefix):
            raise ValueError(
                f"{environment.value} environment requires a {prefix} credential"
            )
        if not self.account_id.strip():
            raise ValueError("Explicit account identity required")

    @property
    def base_url(self) -> str:
        return _ENDPOINTS[self.environment.value][0]

    @property
    def account_stream_url(self) -> str:
        return _ENDPOINTS[self.environment.value][1]

    @property
    def market_stream_url(self) -> str:
        """Public feed shared by both environments; never receives credentials."""
        return MARKET_STREAM_URL
