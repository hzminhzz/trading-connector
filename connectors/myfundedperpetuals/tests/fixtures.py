"""Synthetic provider fixtures. No credentials, no network."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from connectors.myfundedperpetuals.models import MyFundedPerpetualsError, Page, PageCursor

ACCOUNT = "acct-1"
OTHER_ACCOUNT = "acct-2"


def risk_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "observed_at": 1700000001000,
        "marks_complete": True,
        "missing_markets": [],
        "equity": 100500,
        "unrealized_pnl": 250,
        "margin_used": 1000,
        "available_balance": 99000,
        "gross_exposure": 5000,
        "daily_loss_floor": 95000,
        "max_drawdown_floor": 90000,
        "daily_loss_room": 5500,
        "max_drawdown_room": 10500,
        "remaining_profit": 750,
        "remaining_profit_equity": 500,
        "requirements": {
            "daily_loss_pct": 5,
            "max_drawdown_pct": 10,
            "profit_target_pct": 8,
            "consistency_pct": 30,
            "minimum_trading_days": 5,
        },
    }
    payload.update(overrides)
    return payload


def account_payload(account_id: str = ACCOUNT, **overrides: Any) -> dict[str, Any]:
    payload = {
        "id": account_id,
        "account_number": "MFP-1",
        "name": "Challenge",
        "stage": "evaluation",
        "status": "active",
        "starting_balance": 100000,
        "balance": 100250,
        "created_at": 1700000000000,
        "risk": risk_payload(),
    }
    payload.update(overrides)
    return payload


def market_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "market_id": "binance|BTCUSDT",
        "provider": "binance",
        "symbol": "BTC",
        "coin": "BTCUSDT",
        "size_decimals": 3,
        "max_leverage": 50,
        "tick_size": 0.00000001,
        "size_step": 0.001,
        "min_size": 0.001,
        "min_notional": 10,
        "default_venue": True,
        "contract_size": 1,
    }
    payload.update(overrides)
    return payload


def quote_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "status": "ok",
        "market_id": "binance|BTCUSDT",
        "provider": "binance",
        "symbol": "BTC",
        "coin": "BTCUSDT",
        "bid": 117999.5,
        "ask": 118000.5,
        "mid": 118000,
        "time": 1700000002000,
        "fillable": True,
        "requested_side": "buy",
        "requested_size": 0.001,
        "estimated_fill_price": 118000.5,
        "estimated_notional": 118.0005,
        "estimated_fee": 0.05,
        "fee_bps": 4.2,
        "levels_consumed": 1,
        "depth": "standard",
    }
    payload.update(overrides)
    return payload


def position_payload(position_id: str = "pos-1", **overrides: Any) -> dict[str, Any]:
    payload = {
        "id": position_id,
        "account_id": ACCOUNT,
        "market_id": "binance|BTCUSDT",
        "provider": "binance",
        "symbol": "BTC",
        "coin": "BTCUSDT",
        "side": "long",
        "size": 0.001,
        "entry_price": 118000,
        "leverage": 2,
        "margin_mode": "cross",
        "isolated_margin_extra": 0,
        "status": "open",
        "opened_at": 1700000003000,
    }
    payload.update(overrides)
    return payload


def order_payload(order_id: str = "ord-1", **overrides: Any) -> dict[str, Any]:
    payload = {
        "id": order_id,
        "account_id": ACCOUNT,
        "market_id": "binance|BTCUSDT",
        "provider": "binance",
        "symbol": "BTC",
        "coin": "BTCUSDT",
        "type": "market",
        "mode": "market",
        "side": "buy",
        "size": 0.001,
        "expected_price": 118000,
        "leverage": 2,
        "margin_mode": "cross",
        "reduce_only": False,
        "status": "pending",
        "requested_at": 1700000004000,
    }
    payload.update(overrides)
    return payload


def fill_payload(fill_id: str = "fill-1", **overrides: Any) -> dict[str, Any]:
    payload = {
        "id": fill_id,
        "order_id": "ord-1",
        "account_id": ACCOUNT,
        "market_id": "binance|BTCUSDT",
        "symbol": "BTC",
        "price": "118000.5",
        "size": "0.001",
        "notional": 118.0005,
        "fee": 0.05,
        "realized_pnl": 0,
        "time": 1700000005000,
        "side": "buy",
        "order_type": "market",
        "position_side_after": "long",
        "position_size_after": "0.001",
    }
    payload.update(overrides)
    return payload


class FakeSocket:
    def __init__(self, messages: list[Any] | None = None) -> None:
        self.messages = list(messages or [])
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def __aenter__(self) -> FakeSocket:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.closed = True

    async def recv(self) -> str:
        if not self.messages:
            raise StopAsyncIteration
        item = self.messages.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item if isinstance(item, str) else json.dumps(item)

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))


class FailingSocket(FakeSocket):
    async def __aenter__(self) -> FakeSocket:
        raise ConnectionError("replacement failed")


class BlockingSocket(FakeSocket):
    async def recv(self) -> str:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")


class FakeConnect:
    """Records every connect call and returns the next queued socket."""

    def __init__(self, sockets: list[FakeSocket]) -> None:
        self.sockets = list(sockets)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, url: str, **kwargs: Any) -> FakeSocket:
        self.calls.append((url, kwargs))
        return self.sockets.pop(0)


class FakeClient:
    """Minimal reconciliation source with optional failure and paged fills."""

    def __init__(
        self,
        *,
        positions: tuple[dict[str, Any], ...] = (),
        orders: tuple[dict[str, Any], ...] = (),
        fills: tuple[dict[str, Any], ...] = (),
        resolved: tuple[dict[str, Any], ...] = (),
        fail: bool = False,
    ) -> None:
        from connectors.myfundedperpetuals.models import Order, Position

        self.positions = tuple(Position.from_payload(row) for row in positions)
        self.orders = tuple(Order.from_payload(row) for row in orders)
        self.fills = tuple(Order.from_payload(row) for row in fills)
        self.resolved = tuple(Order.from_payload(row) for row in resolved)
        self.fail = fail
        self.calls: list[str] = []

    async def list_positions(self, *, status: str = "open", limit: int = 50, cursor=None) -> Page:
        self.calls.append("positions")
        if self.fail:
            raise MyFundedPerpetualsError("synthetic failure")
        return Page(self.positions, False, None, "positions")

    async def list_orders(self, *, status=None, limit: int = 50, cursor=None) -> Page:
        self.calls.append("orders")
        if self.fail:
            raise MyFundedPerpetualsError("synthetic failure")
        return Page(self.orders, False, None, "orders")

    async def get_order(self, order_id: str):
        self.calls.append(f"order:{order_id}")
        if self.fail:
            raise MyFundedPerpetualsError("synthetic failure")
        return self.resolved[0]

    async def list_fills(self, *, limit: int = 50, cursor=None) -> Page:
        self.calls.append("fills")
        if self.fail:
            raise MyFundedPerpetualsError("synthetic failure")
        if cursor is None:
            return Page(self.fills[:1], True, PageCursor("next", "fills"), "fills")
        return Page(self.fills[1:], False, None, "fills")
