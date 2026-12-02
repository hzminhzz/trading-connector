"""Async Vest Markets REST client. Reads only; every trading mutation is denied.

Wire numerics are decimal strings; they are parsed as ``Decimal`` and never
round-trip through float. Response shapes are undocumented and may change.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Mapping, NoReturn, Sequence
from urllib.parse import urlencode

import httpx

from .auth import StaticToken, TokenSource
from .config import BASE_URL, VestConfig

MUTATION_DENIED = "Vest trading mutations are disabled at the transport boundary; no request was sent"
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_MINT_PATH = "/v3/auth/account-token"
HISTORY_RESOURCES = frozenset(
    {"orders", "trades", "funding", "deposits", "withdrawals", "payouts"}
)
_ACCOUNT_HISTORY = frozenset({"orders", "trades", "funding"})


class VestError(RuntimeError):
    """Base provider error; messages never include the token."""


class VestTransportError(VestError):
    """Network or timeout failure. No outcome is inferred."""


class VestResponseError(VestError):
    """A response did not match the observed shape."""


class VestAPIError(VestError):
    def __init__(
        self,
        status_code: int,
        *,
        code: int | None = None,
        message: str | None = None,
        retry_after: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after = retry_after
        self.payload = dict(payload or {})
        detail = f": {code}" if code is not None else ""
        super().__init__(f"Vest HTTP {status_code}{detail}")


class VestAuthenticationError(VestAPIError):
    """HTTP 401 or provider code 1002."""


class VestRateLimitError(VestAPIError):
    """HTTP 429 or provider code 1003."""


class VestServerError(VestAPIError):
    """HTTP 5xx."""


class VestAccountScopeError(VestError):
    """A row belongs to a different account than configured."""


class VestMutationDenied(PermissionError):
    """A non-read request was refused before any network call."""


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"non-finite JSON number {value}")


def _error_from_response(response: httpx.Response) -> VestAPIError:
    payload: Mapping[str, Any] | None = None
    code: int | None = None
    message: str | None = None
    try:
        parsed = json.loads(
            response.content, parse_float=Decimal, parse_constant=_reject_constant
        )
    except (ValueError, UnicodeDecodeError):
        parsed = None
    if isinstance(parsed, dict):
        payload = parsed
        raw_code = parsed.get("code")
        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
            code = raw_code
        for key in ("msg", "message", "error", "detail"):
            if isinstance(parsed.get(key), str):
                message = parsed[key]
                break
    status = response.status_code
    retry_after = response.headers.get("Retry-After")
    if status == 401 or code == 1002:
        error_class: type[VestAPIError] = VestAuthenticationError
    elif status == 429 or code == 1003:
        error_class = VestRateLimitError
    elif status >= 500:
        error_class = VestServerError
    else:
        error_class = VestAPIError
    return error_class(
        status, code=code, message=message, retry_after=retry_after, payload=payload
    )


class _GuardedTransport(httpx.AsyncBaseTransport):
    """Last HTTP boundary: the token only reaches the gateway, and only reads pass."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        method = request.method.upper()
        if method not in _READ_METHODS and not (
            method == "POST" and request.url.path == _MINT_PATH
        ):
            raise VestMutationDenied(MUTATION_DENIED)
        if request.url.scheme != "https" or request.url.host != "api-gateway.hz.vestmarkets.com":
            raise PermissionError(f"Vest tokens may only be sent to {BASE_URL}")
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class VestClient:
    """Read-only Vest gateway client. Mutations are refused below the API."""

    def __init__(
        self,
        config: VestConfig,
        *,
        tokens: TokenSource | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(config, VestConfig):
            raise TypeError("config must be a VestConfig")
        self.config = config
        if tokens is None:
            if config.user_token is None:
                raise ValueError("user_token or a TokenSource is required")
            tokens = StaticToken(config.user_token)
        self._tokens = tokens
        self._account_tokens: dict[str, str] = {}
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            transport=_GuardedTransport(transport or httpx.AsyncHTTPTransport()),
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "trading-connector/vest"},
        )

    async def __aenter__(self) -> VestClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    # --- Transport ---

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
        token: str | None = None,
    ) -> Any:
        method = method.upper()
        if method not in _READ_METHODS and not (method == "POST" and path == _MINT_PATH):
            raise VestMutationDenied(MUTATION_DENIED)
        target = path
        if params:
            query = urlencode(
                [(key, value) for key, value in params.items() if value is not None]
            )
            if query:
                target = f"{path}?{query}"
        headers = {"Authorization": f"Bearer {token or self._tokens.user_token()}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self._http.request(
                method, target, headers=headers, json=body
            )
        except httpx.TimeoutException as exc:
            raise VestTransportError("Vest request timed out; outcome not inferred") from exc
        except httpx.HTTPError as exc:
            raise VestTransportError("Vest transport failure") from exc
        if response.status_code >= 400:
            raise _error_from_response(response)
        try:
            return json.loads(
                response.content, parse_float=Decimal, parse_constant=_reject_constant
            )
        except (ValueError, UnicodeDecodeError) as exc:
            raise VestResponseError("Vest response was not valid JSON") from exc

    def _resolve_account(self, account_id: str | None) -> str | None:
        """Reject an override that conflicts with the configured account."""
        if account_id is not None and (not isinstance(account_id, str) or not account_id):
            raise ValueError("account_id must be a non-empty string")
        configured = self.config.account_id
        if account_id is not None and configured is not None and account_id != configured:
            raise VestAccountScopeError(
                "account_id override conflicts with the configured account"
            )
        return account_id or configured

    def _check_scoped_rows(self, rows: Sequence[Any]) -> None:
        """Account-scoped response: a present id must match; a missing id is allowed."""
        configured = self.config.account_id
        if configured is None:
            return
        for row in rows:
            if not isinstance(row, dict):
                raise VestResponseError("Vest response row was not an object")
            found = row.get("account_id", row.get("accountId"))
            if found is not None and str(found) != configured:
                raise VestAccountScopeError(
                    "Vest response belongs to a different account than configured"
                )

    def _filter_account_rows(
        self, rows: Sequence[Any], *, require_present: bool
    ) -> list[dict[str, Any]]:
        """All-account response: keep the configured account, fail closed otherwise."""
        configured = self.config.account_id
        kept: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                raise VestResponseError("Vest response row was not an object")
            if configured is None:
                kept.append(row)
                continue
            found = row.get("account_id", row.get("accountId"))
            if found is None:
                raise VestAccountScopeError(
                    "Vest row has no account id; cannot bind it to the configured account"
                )
            if str(found) == configured:
                kept.append(row)
        if require_present and configured is not None and not kept:
            raise VestAccountScopeError(
                "configured account is not present in the Vest response"
            )
        return kept

    # --- Auth ---

    async def mint_account_token(self, account_id: str) -> dict[str, Any]:
        """Mint a per-account JWT from the user token. Kept in memory only."""
        resolved_account = self._resolve_account(account_id)
        if resolved_account is None:
            raise ValueError("account_id required")
        account_id = resolved_account
        data = await self._request("POST", _MINT_PATH, body={"accountId": account_id})
        if not isinstance(data, dict) or not isinstance(data.get("accessToken"), str):
            raise VestResponseError("Vest account-token response had no accessToken")
        self._account_tokens[account_id] = data["accessToken"]
        return data

    def account_token(self, account_id: str) -> str:
        try:
            return self._account_tokens[account_id]
        except KeyError as exc:
            raise VestError("no account token; call mint_account_token first") from exc

    # --- Reads ---

    async def get_accounts(self) -> list[dict[str, Any]]:
        data = await self._request(
            "GET", "/v3/accounts", params={"active": "true", "limit": 500}
        )
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accounts, list):
            raise VestResponseError("Vest accounts response had no accounts list")
        return self._filter_account_rows(accounts, require_present=True)

    async def get_active_capital_account(self) -> dict[str, Any]:
        data = await self._request("GET", "/v3/capital/accounts/active")
        if not isinstance(data, dict):
            raise VestResponseError("Vest active account response was not an object")
        accounts = data.get("accounts")
        if isinstance(accounts, list):
            return {**data, "accounts": self._filter_account_rows(accounts, require_present=True)}
        self._check_scoped_rows([data])
        return data

    async def get_positions(
        self, account_id: str | None = None, *, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        account = self._resolve_account(account_id)
        if account is None:
            raise ValueError("account_id required: pass it or configure VestConfig.account_id")
        data = await self._request(
            "GET",
            "/v3/positions",
            params={"account_id": account, "limit": limit, "offset": offset},
        )
        if not isinstance(data, dict) or not isinstance(data.get("positions"), list):
            raise VestResponseError("Vest positions response had no positions list")
        self._check_scoped_rows(data["positions"])
        return data

    async def get_open_positions(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v3/positions/opened")
        positions = data.get("positions") if isinstance(data, dict) else None
        if not isinstance(positions, list):
            raise VestResponseError("Vest opened-positions response had no positions list")
        return self._filter_account_rows(positions, require_present=False)

    async def get_open_orders(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v3/positions/opened-orders")
        orders = data.get("orders") if isinstance(data, dict) else None
        if not isinstance(orders, list):
            raise VestResponseError("Vest opened-orders response had no orders list")
        return self._filter_account_rows(orders, require_present=False)

    async def get_exchange_info(self) -> dict[str, Any]:
        data = await self._request("GET", "/v3/exchangeInfo")
        if not isinstance(data, dict) or not isinstance(data.get("symbols"), list):
            raise VestResponseError("Vest exchangeInfo response had no symbols list")
        return data

    async def get_history(
        self,
        resource: str,
        *,
        account_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        from_ts: int | None = None,
        to_ts: int | None = None,
        sort_by: str | None = None,
        sort_dir: str | None = None,
        filters: Mapping[str, str | Sequence[str]] | None = None,
    ) -> dict[str, Any]:
        if resource not in HISTORY_RESOURCES:
            raise ValueError(f"unknown history resource {resource!r}")
        reserved = {"account_id", "limit", "cursor", "from", "to", "sort_by", "sort_dir"}
        conflicts = sorted(set(filters or {}) & reserved)
        if conflicts:
            raise ValueError(f"filters must not set reserved keys: {conflicts}")
        params: dict[str, Any] = {
            "sort_by": sort_by,
            "sort_dir": sort_dir,
            "account_id": self._resolve_account(account_id),
            "from": from_ts,
            "to": to_ts,
            "limit": limit,
            "cursor": cursor,
        }
        for key, value in (filters or {}).items():
            params[key] = ",".join(value) if isinstance(value, (list, tuple)) else value
        data = await self._request("GET", f"/v3/history/{resource}", params=params)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise VestResponseError("Vest history response had no items list")
        if resource in _ACCOUNT_HISTORY:
            self._check_scoped_rows(data["items"])
        return data
