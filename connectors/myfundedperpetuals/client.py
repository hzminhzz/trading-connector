"""Async MyFundedPerps REST transport. Every mutation is refused before I/O."""
from __future__ import annotations

import json
import string
from decimal import Decimal
from typing import Any, AsyncIterator, Callable, Mapping
from urllib.parse import quote

import httpx

from .config import MyFundedPerpetualsConfig
from .models import (
    Account,
    AccountScopeError,
    AmbiguousOrderOutcome,
    CancelAcknowledgment,
    Fill,
    Market,
    MyFundedPerpetualsError,
    MutationDenied,
    Order,
    Page,
    PageCursor,
    Position,
    PreparedMutation,
    ProviderTransportError,
    Quote,
    TradingPolicy,
    error_from_response,
)

MUTATION_DENIED = (
    "MyFundedPerps mutations are disabled at the transport boundary; no request was sent"
)
_PRINTABLE = set(string.printable) - set("\t\n\r\x0b\x0c")
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_PAGE_LIMIT = 100


class _GuardedTransport(httpx.AsyncBaseTransport):
    """Last HTTP boundary: even a raw client.post() is denied before dispatch."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.method.upper() not in _READ_METHODS:
            raise MutationDenied(MUTATION_DENIED)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def _wire_number(value: Decimal) -> int | Decimal:
    """Wire contract is a JSON number; keep Decimal for exact token serialization."""
    if value == value.to_integral_value():
        return int(value)
    return value


def _identifier(value: Any, name: str, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError(f"{name} must be 1-{limit} characters")
    if any(character not in _PRINTABLE for character in value):
        raise ValueError(f"{name} must be printable ASCII")
    return value


def _positive(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise ValueError(f"{name} must be a Decimal")
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _scope(path: str, params: Mapping[str, Any]) -> str:
    return path + "?" + "&".join(f"{key}={params[key]}" for key in sorted(params))


def ambiguous_mutation_outcome(
    exc: BaseException, *, idempotency_key: str, client_order_id: str
) -> AmbiguousOrderOutcome:
    """Transport failure during a mutation is unknown, never a rejection."""
    return AmbiguousOrderOutcome(
        "Mutation outcome unknown; retry only with the same idempotency key after reconciliation",
        idempotency_key=idempotency_key,
        client_order_id=client_order_id,
        cause=exc,
    )


class MyFundedPerpetualsClient:
    """Account-bound REST client for MyFundedPerps. Reads only; writes are prepared and denied."""

    def __init__(
        self,
        config: MyFundedPerpetualsConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.config = config
        self._client = httpx.AsyncClient(
            base_url=config.base_url,
            transport=_GuardedTransport(transport or httpx.AsyncHTTPTransport()),
            timeout=timeout,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {config.api_key}",
                "Accept": "application/json",
            },
        )

    async def __aenter__(self) -> MyFundedPerpetualsClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        try:
            response = await self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"Provider transport failure: {type(exc).__name__}") from exc
        try:
            payload = json.loads(response.content, parse_float=Decimal)
        except ValueError:
            payload = None
        if response.status_code >= 400:
            raise error_from_response(response.status_code, payload, response.headers)
        if not isinstance(payload, Mapping):
            raise MyFundedPerpetualsError("Unexpected provider response encoding")
        return payload

    def _require_account(self, account_id: Any, what: str) -> None:
        if account_id != self.config.account_id:
            raise AccountScopeError(f"{what} belongs to an account outside the configured identity")

    def _page(
        self, payload: Mapping[str, Any], parser: Callable[[Mapping[str, Any]], Any], scope: str
    ) -> Page:
        data = payload.get("data")
        if not isinstance(data, list):
            raise MyFundedPerpetualsError("Provider page has no data array")
        items = tuple(parser(row) for row in data)
        has_more = payload.get("has_more") is True
        next_value = payload.get("next_cursor")
        next_cursor = None
        if has_more:
            if not isinstance(next_value, str):
                raise MyFundedPerpetualsError("Provider reported more pages without a cursor")
            next_cursor = PageCursor(next_value, scope)
        return Page(
            items=items,
            has_more=has_more,
            next_cursor=next_cursor,
            scope=scope,
        )

    async def _paged(
        self,
        path: str,
        params: Mapping[str, Any],
        parser: Callable[[Mapping[str, Any]], Any],
        cursor: PageCursor | None,
        max_pages: int,
    ) -> AsyncIterator[Page]:
        scope = _scope(path, params)
        seen: set[str] = set()
        current = cursor
        for _ in range(max_pages):
            query = dict(params)
            if current is not None:
                if current.scope != scope:
                    raise ValueError("Cursor belongs to a different query")
                if current.value in seen:
                    raise MyFundedPerpetualsError("Repeated pagination cursor")
                seen.add(current.value)
                query["cursor"] = current.value
            page = self._page(await self._get(path, query), parser, scope)
            yield page
            if not page.has_more:
                return
            current = page.next_cursor
        raise MyFundedPerpetualsError("Pagination safety limit")

    # --- Read-only account discovery and state ---

    async def list_accounts(self) -> tuple[Account, ...]:
        payload = await self._get("/v1/accounts")
        data = payload.get("data")
        if not isinstance(data, list):
            raise MyFundedPerpetualsError("Provider response has no account array")
        return tuple(Account.from_payload(row) for row in data)

    async def get_account(self) -> Account:
        payload = await self._get(f"/v1/accounts/{quote(self.config.account_id, safe='')}")
        account = Account.from_payload(payload.get("data"))
        self._require_account(account.id, "Account")
        return account

    async def get_trading_policy(self) -> TradingPolicy:
        payload = await self._get(
            f"/v1/accounts/{quote(self.config.account_id, safe='')}/trading-policy"
        )
        policy = TradingPolicy.from_payload(payload.get("data"))
        self._require_account(policy.account_id, "Trading policy")
        return policy

    async def list_positions(
        self, *, status: str = "open", limit: int = 50, cursor: PageCursor | None = None
    ) -> Page:
        if status not in ("open", "closed"):
            raise ValueError("status must be open or closed")
        if status == "open" and cursor is not None:
            raise ValueError("Open positions are a complete bounded set without a cursor")
        params: dict[str, Any] = {
            "account_id": self.config.account_id,
            "status": status,
            "limit": _page_limit(limit),
        }
        page = self._page(
            await self._get("/v1/positions", _with_cursor("/v1/positions", params, cursor)),
            Position.from_payload,
            _scope("/v1/positions", params),
        )
        for position in page.items:
            self._require_account(position.account_id, "Position")
        return page

    async def get_position(self, position_id: str) -> Position:
        payload = await self._get(f"/v1/positions/{quote(_identifier(position_id, 'position_id'), safe='')}")
        position = Position.from_payload(payload.get("data"))
        self._require_account(position.account_id, "Position")
        return position

    async def list_orders(
        self, *, status: str | None = None, limit: int = 50, cursor: PageCursor | None = None
    ) -> Page:
        if status not in (None, "working"):
            raise ValueError("status must be working or omitted")
        params: dict[str, Any] = {"account_id": self.config.account_id, "limit": _page_limit(limit)}
        if status is not None:
            params["status"] = status
        page = self._page(
            await self._get("/v1/orders", _with_cursor("/v1/orders", params, cursor)),
            Order.from_payload,
            _scope("/v1/orders", params),
        )
        for order in page.items:
            self._require_account(order.account_id, "Order")
        return page

    async def get_order(self, order_id: str) -> Order:
        payload = await self._get(f"/v1/orders/{quote(_identifier(order_id, 'order_id'), safe='')}")
        order = Order.from_payload(payload.get("data"))
        self._require_account(order.account_id, "Order")
        return order

    async def get_order_by_client_id(self, client_order_id: str) -> Order | None:
        params = {
            "account_id": self.config.account_id,
            "client_order_id": _identifier(client_order_id, "client_order_id"),
        }
        payload = await self._get("/v1/orders", params)
        page = self._page(payload, Order.from_payload, _scope("/v1/orders", params))
        if len(page.items) > 1:
            raise MyFundedPerpetualsError("Provider returned multiple orders for one client ID")
        if not page.items:
            return None
        self._require_account(page.items[0].account_id, "Order")
        return page.items[0]

    async def list_fills(self, *, limit: int = 50, cursor: PageCursor | None = None) -> Page:
        params: dict[str, Any] = {"account_id": self.config.account_id, "limit": _page_limit(limit)}
        page = self._page(
            await self._get("/v1/fills", _with_cursor("/v1/fills", params, cursor)),
            Order.from_payload,
            _scope("/v1/fills", params),
        )
        for order in page.items:
            self._require_account(order.account_id, "Fill")
        return page

    async def iter_orders(self, *, status: str | None = None, limit: int = 50) -> AsyncIterator[Order]:
        params: dict[str, Any] = {"account_id": self.config.account_id, "limit": _page_limit(limit)}
        if status is not None:
            params["status"] = status
        async for page in self._paged("/v1/orders", params, Order.from_payload, None, 100):
            for order in page.items:
                self._require_account(order.account_id, "Order")
                yield order

    async def iter_fills(self, *, limit: int = 50) -> AsyncIterator[Order]:
        params: dict[str, Any] = {"account_id": self.config.account_id, "limit": _page_limit(limit)}
        async for page in self._paged("/v1/fills", params, Order.from_payload, None, 100):
            for order in page.items:
                self._require_account(order.account_id, "Fill")
                yield order

    async def iter_closed_positions(self, *, limit: int = 50) -> AsyncIterator[Position]:
        params: dict[str, Any] = {
            "account_id": self.config.account_id,
            "status": "closed",
            "limit": _page_limit(limit),
        }
        async for page in self._paged("/v1/positions", params, Position.from_payload, None, 100):
            for position in page.items:
                self._require_account(position.account_id, "Position")
                yield position

    # --- Public market data ---

    async def list_markets(self, *, include_alternate_venues: bool = False) -> tuple[Market, ...]:
        params = {"venues": "all"} if include_alternate_venues else None
        payload = await self._get("/v1/markets", params)
        data = payload.get("data")
        if not isinstance(data, list):
            raise MyFundedPerpetualsError("Provider response has no market array")
        return tuple(Market.from_payload(row) for row in data)

    async def get_market(self, market_id: str) -> Market:
        payload = await self._get(f"/v1/markets/{quote(_identifier(market_id, 'market_id'), safe='')}")
        return Market.from_payload(payload.get("data"))

    async def get_quote(
        self, market_id: str, *, side: str | None = None, size: Decimal | None = None
    ) -> Quote:
        if (side is None) != (size is None):
            raise ValueError("side and size must be supplied together")
        params: dict[str, Any] = {}
        if side is not None:
            if side not in ("buy", "sell"):
                raise ValueError("side must be buy or sell")
            params = {"side": side, "size": _wire_number(_positive(size, "size"))}
        path = f"/v1/markets/{quote(_identifier(market_id, 'market_id'), safe='')}/quote"
        return Quote.from_payload((await self._get(path, params)).get("data"))

    # --- Standard order lifecycle: exact wire request, never dispatched ---

    def prepare_order(
        self,
        *,
        client_order_id: str,
        idempotency_key: str,
        market_id: str,
        side: str,
        size: Decimal,
        leverage: Decimal,
        margin_mode: str,
        expected_price: Decimal | None = None,
        order_type: str = "market",
        reduce_only: bool = False,
        limit_price: Decimal | None = None,
        time_in_force: str | None = None,
        gtd_expires_at: int | None = None,
    ) -> PreparedMutation:
        if order_type not in ("market", "limit"):
            raise ValueError("Only market and limit orders are supported")
        if side not in ("buy", "sell"):
            raise ValueError("side must be buy or sell")
        if margin_mode not in ("cross", "isolated"):
            raise ValueError("margin_mode must be cross or isolated")
        if time_in_force not in (None, "ioc", "fok", "gtd"):
            raise ValueError("time_in_force must be ioc, fok, gtd or omitted")
        if time_in_force == "gtd" and (gtd_expires_at is None or gtd_expires_at <= 0):
            raise ValueError("gtd orders require gtd_expires_at")
        if time_in_force != "gtd" and gtd_expires_at is not None:
            raise ValueError("gtd_expires_at is only valid with gtd")
        if order_type == "market" and expected_price is None:
            raise ValueError("market orders require expected_price")
        if order_type == "limit" and limit_price is None:
            raise ValueError("limit orders require limit_price")
        body: dict[str, Any] = {
            "client_order_id": _identifier(client_order_id, "client_order_id"),
            "type": order_type,
            "account_id": self.config.account_id,
            "market_id": _identifier(market_id, "market_id"),
            "side": side,
            "size": _wire_number(_positive(size, "size")),
            "leverage": _wire_number(_positive(leverage, "leverage")),
            "margin_mode": margin_mode,
            "reduce_only": bool(reduce_only),
        }
        if expected_price is not None:
            body["expected_price"] = _wire_number(_positive(expected_price, "expected_price"))
        if limit_price is not None:
            body["limit_price"] = _wire_number(_positive(limit_price, "limit_price"))
        if time_in_force is not None:
            body["time_in_force"] = time_in_force
        if gtd_expires_at is not None:
            body["gtd_expires_at"] = gtd_expires_at
        return PreparedMutation(
            "POST",
            "/v1/orders",
            {"Idempotency-Key": _identifier(idempotency_key, "idempotency_key")},
            body,
        )

    def prepare_close_position(
        self,
        position_id: str,
        *,
        client_order_id: str,
        idempotency_key: str,
        size: Decimal | None = None,
        expected_price: Decimal | None = None,
        close_type: str = "market",
        limit_price: Decimal | None = None,
    ) -> PreparedMutation:
        if close_type not in ("market", "limit"):
            raise ValueError("Only market and limit closes are supported")
        if close_type == "limit" and limit_price is None:
            raise ValueError("limit closes require limit_price")
        body: dict[str, Any] = {
            "client_order_id": _identifier(client_order_id, "client_order_id"),
            "type": close_type,
        }
        if size is not None:
            body["size"] = _wire_number(_positive(size, "size"))
        if expected_price is not None:
            body["expected_price"] = _wire_number(_positive(expected_price, "expected_price"))
        if limit_price is not None:
            body["limit_price"] = _wire_number(_positive(limit_price, "limit_price"))
        return PreparedMutation(
            "POST",
            f"/v1/positions/{quote(_identifier(position_id, 'position_id'), safe='')}/close",
            {"Idempotency-Key": _identifier(idempotency_key, "idempotency_key")},
            body,
        )

    def prepare_modify_order(
        self, order_id: str, *, price: Decimal, size: Decimal | None = None
    ) -> PreparedMutation:
        body: dict[str, Any] = {"price": _wire_number(_positive(price, "price"))}
        if size is not None:
            body["size"] = _wire_number(_positive(size, "size"))
        return PreparedMutation(
            "PATCH",
            f"/v1/orders/{quote(_identifier(order_id, 'order_id'), safe='')}",
            {},
            body,
        )

    def prepare_cancel_order(self, order_id: str) -> PreparedMutation:
        return PreparedMutation(
            "DELETE",
            f"/v1/orders/{quote(_identifier(order_id, 'order_id'), safe='')}",
            {},
            None,
        )

    async def place_order(self, **kwargs: Any) -> Order:
        raise MutationDenied(MUTATION_DENIED, self.prepare_order(**kwargs))

    async def close_position(self, position_id: str, **kwargs: Any) -> Order:
        raise MutationDenied(MUTATION_DENIED, self.prepare_close_position(position_id, **kwargs))

    async def modify_order(self, order_id: str, **kwargs: Any) -> Order:
        raise MutationDenied(MUTATION_DENIED, self.prepare_modify_order(order_id, **kwargs))

    async def cancel_order(self, order_id: str) -> CancelAcknowledgment:
        raise MutationDenied(MUTATION_DENIED, self.prepare_cancel_order(order_id))

    @staticmethod
    def interpret_order_response(
        status: int, payload: Any, *, client_order_id: str | None = None
    ) -> Order:
        """Pure response mapping for a mutation that another owner may later authorize."""
        if status in (200, 201):
            data = payload.get("data") if isinstance(payload, Mapping) else None
            try:
                if not isinstance(data, Mapping):
                    raise ValueError("Order response data is not an object")
                order = Order.from_payload(data)
            except (TypeError, ValueError) as exc:
                order_id = data.get("id") if isinstance(data, Mapping) else None
                raise AmbiguousOrderOutcome(
                    "Provider accepted an order but the response could not be parsed",
                    client_order_id=client_order_id,
                    order_id=order_id if isinstance(order_id, str) else None,
                    cause=exc,
                ) from exc
            if client_order_id is not None and order.client_order_id not in (
                None,
                client_order_id,
            ):
                raise AmbiguousOrderOutcome(
                    "Provider order identity does not match the submitted client order ID",
                    client_order_id=client_order_id,
                    order_id=order.id,
                )
            return order
        raise error_from_response(status, payload)

    @staticmethod
    def interpret_cancel_response(status: int, payload: Any) -> CancelAcknowledgment:
        if status == 200 and isinstance(payload, Mapping):
            data = payload.get("data")
            if isinstance(data, Mapping) and isinstance(data.get("id"), str):
                return CancelAcknowledgment(
                    order_id=data["id"],
                    canceled=data.get("canceled") is True,
                    queued=data.get("queued") is True,
                )
            raise MyFundedPerpetualsError("Cancel response has no order identity")
        raise error_from_response(status, payload)


def _page_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _PAGE_LIMIT:
        raise ValueError(f"limit must be 1-{_PAGE_LIMIT}")
    return limit


def _with_cursor(
    path: str, params: Mapping[str, Any], cursor: PageCursor | None
) -> dict[str, Any]:
    query = dict(params)
    if cursor is not None:
        if cursor.scope != _scope(path, params):
            raise ValueError("Cursor belongs to a different query")
        query["cursor"] = cursor.value
    return query


__all__ = [
    "Fill",
    "MUTATION_DENIED",
    "MyFundedPerpetualsClient",
    "ambiguous_mutation_outcome",
]
