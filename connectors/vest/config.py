"""Fail-closed Vest session identity.

Vest has no API key. The connector uses the short-lived user JWT that the Vest
web page holds in memory; it is never read from disk and never sent anywhere
but the official gateway.
"""
from __future__ import annotations

from dataclasses import dataclass, field

BASE_URL = "https://api-gateway.hz.vestmarkets.com"
_PRINTABLE = frozenset(chr(code) for code in range(0x20, 0x7F))


def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} required")
    if value != value.strip():
        raise ValueError(f"{name} must not contain surrounding whitespace")
    if any(character.isspace() for character in value):
        raise ValueError(f"{name} must not contain whitespace")
    if any(character not in _PRINTABLE for character in value):
        raise ValueError(f"{name} must be printable ASCII")
    return value


@dataclass(frozen=True)
class VestConfig:
    """Explicit session token and optional account binding."""

    user_token: str | None = field(default=None, repr=False)
    account_id: str | None = None

    def __post_init__(self) -> None:
        if self.user_token is not None:
            object.__setattr__(self, "user_token", _text(self.user_token, "user_token"))
        if self.account_id is not None:
            object.__setattr__(self, "account_id", _text(self.account_id, "account_id"))

    @property
    def base_url(self) -> str:
        """Fixed official host; the token is never sent anywhere else."""
        return BASE_URL
