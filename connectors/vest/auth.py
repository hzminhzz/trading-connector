"""Token sources for the Vest web session.

Vest tokens are memory-only in the Vest page, so a live bridge (extension or
userscript) implements ``TokenSource`` and the client asks it per request.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@runtime_checkable
class TokenSource(Protocol):
    """Returns the current Vest user JWT. Must never persist it."""

    def user_token(self) -> str: ...


@dataclass(frozen=True)
class StaticToken:
    """A manually supplied, short-lived user token."""

    token: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.token, str) or not self.token.strip():
            raise ValueError("token required")
        if any(character.isspace() for character in self.token):
            raise ValueError("token must not contain whitespace")

    def user_token(self) -> str:
        return self.token
