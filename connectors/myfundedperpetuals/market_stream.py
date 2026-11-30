"""Public MyFundedPerps market data stream. Credentials are never accepted."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Mapping

from .config import MARKET_STREAM_URL
from .models import StreamProtocolError, StreamStaleError, to_decimal

CHANNELS = frozenset({"ticks", "books", "trades", "candles", "marketStats", "status"})
INTERVALS = frozenset(
    {"1s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "8h", "12h", "1d", "3d", "1w", "1M"}
)


def _default_connect(url: str, **kwargs: Any) -> Any:
    import websockets

    return websockets.connect(url, **kwargs)


@dataclass(frozen=True)
class BookLevel:
    price: Decimal
    size: Decimal
    count: int | None = None


@dataclass(frozen=True)
class Book:
    provider: str
    symbol: str
    time: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    received_at: str | None = None


@dataclass(frozen=True)
class Tick:
    provider: str
    symbol: str
    kind: str
    price: Decimal
    time: int
    received_at: str | None = None


@dataclass(frozen=True)
class Trade:
    provider: str
    symbol: str
    trade_id: str
    side: str
    price: Decimal
    size: Decimal
    time: int
    received_at: str | None = None


@dataclass(frozen=True)
class Candle:
    provider: str
    symbol: str
    interval: str
    open_time: int
    close_time: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal | None
    trades: int | None
    is_final: bool
    received_at: str | None = None


@dataclass(frozen=True)
class Subscription:
    id: int
    channel: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class MarketStreamHealth:
    connected: bool
    subscriptions: int
    draining: bool
    last_frame_at: float | None
    restarts: int
    complete_subscriptions: tuple[int, ...]


def _subscription_payload(
    channel: str,
    *,
    symbols: tuple[str, ...] = (),
    providers: tuple[str, ...] | None = None,
    intervals: tuple[str, ...] | None = None,
    history_limit: int | None = None,
) -> dict[str, Any]:
    """Validated subscription payload; the public socket never carries credentials."""
    if channel not in CHANNELS:
        raise ValueError(f"Unsupported channel: {channel}")
    if channel == "status":
        if symbols:
            raise ValueError("status subscriptions take no symbols")
    elif not 1 <= len(symbols) <= 32:
        raise ValueError("symbols must contain 1-32 exact venue symbols")
    if providers is not None and len(providers) > 6:
        raise ValueError("providers must contain at most 6 entries")
    payload: dict[str, Any] = {}
    if symbols:
        payload["symbols"] = list(symbols)
    if providers:
        payload["providers"] = list(providers)
    if channel == "candles":
        if not intervals:
            raise ValueError("candles require explicit intervals")
        invalid = set(intervals) - INTERVALS
        if invalid:
            raise ValueError(f"Unsupported candle intervals: {sorted(invalid)}")
        payload["intervals"] = list(intervals)
        if history_limit is not None:
            if history_limit < 0:
                raise ValueError("history_limit must not be negative")
            payload["historyLimit"] = history_limit
    elif intervals is not None or history_limit is not None:
        raise ValueError("intervals and history_limit are only valid for candles")
    return payload


def subscription_frame(
    subscription_id: int,
    channel: str,
    *,
    symbols: tuple[str, ...] = (),
    providers: tuple[str, ...] | None = None,
    intervals: tuple[str, ...] | None = None,
    history_limit: int | None = None,
) -> Mapping[str, Any]:
    payload = _subscription_payload(
        channel,
        symbols=symbols,
        providers=providers,
        intervals=intervals,
        history_limit=history_limit,
    )
    return {"op": "sub", "id": subscription_id, "channel": channel, "payload": payload}


class MarketStream:
    """Multiplexed public socket: no key, no durable replay, no fill ledger."""

    def __init__(
        self,
        *,
        connect: Callable[..., Any] | None = None,
        idle_timeout: float = 75.0,
        max_restarts: int = 3,
        base_delay: float = 1.0,
        handover_timeout: float = 30.0,
    ) -> None:
        self._connect = connect or _default_connect
        self.idle_timeout = idle_timeout
        self.max_restarts = max_restarts
        self.base_delay = base_delay
        self.handover_timeout = handover_timeout
        self._subscriptions: dict[int, Subscription] = {}
        self._sub_ids: dict[str, int] = {}
        self._complete: set[int] = set()
        self._books: dict[tuple[str, str], Book] = {}
        self._ticks: dict[tuple[str, str, str], Tick] = {}
        self._trades: dict[tuple[str, str, str], Trade] = {}
        self._candles: dict[tuple[str, str, str, int], Candle] = {}
        self._stats: dict[tuple[str, str], dict[str, Any]] = {}
        self._provider_status: dict[str, str] = {}
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 1
        self._connected = False
        self._draining = False
        self._last_frame_at: float | None = None
        self._restarts = 0
        self._stop = False
        self._active_socket: Any = None

    @property
    def health(self) -> MarketStreamHealth:
        return MarketStreamHealth(
            connected=self._connected,
            subscriptions=len(self._subscriptions),
            draining=self._draining,
            last_frame_at=self._last_frame_at,
            restarts=self._restarts,
            complete_subscriptions=tuple(sorted(self._complete)),
        )

    def book(self, provider: str, symbol: str) -> Book | None:
        return self._books.get((provider, symbol))

    def tick(self, provider: str, symbol: str, kind: str) -> Tick | None:
        return self._ticks.get((provider, symbol, kind))

    def candle(
        self, provider: str, symbol: str, interval: str, open_time: int
    ) -> Candle | None:
        return self._candles.get((provider, symbol, interval, open_time))

    @property
    def trades(self) -> tuple[Trade, ...]:
        return tuple(self._trades.values())

    @property
    def candles(self) -> tuple[Candle, ...]:
        return tuple(self._candles.values())

    def market_stats(self, provider: str, symbol: str) -> Mapping[str, Any]:
        return dict(self._stats.get((provider, symbol), {}))

    def provider_status(self, provider: str) -> str | None:
        return self._provider_status.get(provider)

    def stop(self) -> None:
        self._stop = True

    async def subscribe(
        self,
        channel: str,
        *,
        symbols: tuple[str, ...] = (),
        providers: tuple[str, ...] | None = None,
        intervals: tuple[str, ...] | None = None,
        history_limit: int | None = None,
    ) -> int:
        payload = _subscription_payload(
            channel,
            symbols=symbols,
            providers=providers,
            intervals=intervals,
            history_limit=history_limit,
        )
        subscription_id = self._allocate_id()
        self._subscriptions[subscription_id] = Subscription(subscription_id, channel, payload)
        if self._connected:
            await self._send(
                {"op": "sub", "id": subscription_id, "channel": channel, "payload": payload}
            )
        return subscription_id

    async def unsubscribe(self, subscription_id: int) -> None:
        if subscription_id not in self._subscriptions:
            return
        self._subscriptions.pop(subscription_id, None)
        self._complete.discard(subscription_id)
        if self._connected:
            await self._send({"op": "unsub", "id": subscription_id})

    async def fetch_candles_history(
        self,
        *,
        provider: str,
        symbol: str,
        interval: str,
        limit: int,
        start_time: int | None = None,
        end_time: int | None = None,
        price_kind: str | None = None,
        timeout: float = 30.0,
    ) -> tuple[Candle, ...]:
        if not self._connected:
            raise StreamProtocolError("Market stream is not connected")
        if interval not in INTERVALS:
            raise ValueError(f"Unsupported candle interval: {interval}")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        payload: dict[str, Any] = {
            "provider": provider,
            "symbol": symbol,
            "interval": interval,
            "limit": limit,
        }
        if start_time is not None:
            payload["startTime"] = start_time
        if end_time is not None:
            payload["endTime"] = end_time
        if price_kind is not None:
            if price_kind not in ("trade", "mark"):
                raise ValueError("price_kind must be trade or mark")
            payload["priceKind"] = price_kind
        request_id = self._allocate_id()
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        await self._send(
            {
                "op": "req",
                "id": request_id,
                "method": "candles.history",
                "payload": payload,
            }
        )
        try:
            result = await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending.pop(request_id, None)
        if not isinstance(result, list):
            raise StreamProtocolError("candles.history result is not an array")
        return tuple(self._candle(event) for event in result)

    def _allocate_id(self) -> int:
        subscription_id = self._next_id
        self._next_id += 1
        return subscription_id

    async def _send(self, frame: Mapping[str, Any]) -> None:
        socket = self._socket
        await socket.send(json.dumps(frame))

    @property
    def _socket(self) -> Any:
        if self._active_socket is None:
            raise StreamProtocolError("Market stream is not connected")
        return self._active_socket

    async def run_once(self, *, max_frames: int | None = None) -> None:
        self._draining = False
        cm = self._connect(
            MARKET_STREAM_URL, max_size=2**23, ping_interval=30, ping_timeout=30
        )
        socket = await cm.__aenter__()
        self._active_socket = socket
        self._connected = True
        frames = 0
        try:
            await self._resubscribe(socket)
            while not self._stop:
                try:
                    raw = await asyncio.wait_for(socket.recv(), timeout=self.idle_timeout)
                except asyncio.TimeoutError as exc:
                    raise StreamStaleError("No market stream frame within the liveness window") from exc
                except StopAsyncIteration:
                    break
                self._last_frame_at = time.monotonic()
                action = self._handle(self._decode(raw))
                if action == "end":
                    break
                if action == "drain":
                    replacement = await self._replacement()
                    if replacement is None:
                        continue
                    try:
                        await cm.__aexit__(None, None, None)
                    except Exception:  # noqa: BLE001 - replacement is already ready
                        pass
                    cm, socket = replacement
                    self._active_socket = socket
                    self._draining = False
                    continue
                frames += 1
                if max_frames is not None and frames >= max_frames:
                    break
        finally:
            self._connected = False
            self._active_socket = None
            await cm.__aexit__(None, None, None)

    async def _resubscribe(self, socket: Any) -> None:
        for subscription in self._subscriptions.values():
            await socket.send(
                json.dumps(
                    {
                        "op": "sub",
                        "id": subscription.id,
                        "channel": subscription.channel,
                        "payload": subscription.payload,
                    }
                )
            )

    async def _replacement(self) -> tuple[Any, Any] | None:
        """Open a replacement, await its snapshot boundaries, keep the old socket on failure."""
        try:
            cm = self._connect(
                MARKET_STREAM_URL, max_size=2**23, ping_interval=30, ping_timeout=30
            )
            socket = await cm.__aenter__()
        except Exception:  # noqa: BLE001 - keep reading the draining socket
            return None
        saved = (
            dict(self._sub_ids),
            set(self._complete),
            dict(self._books),
            dict(self._ticks),
            dict(self._candles),
            {key: dict(value) for key, value in self._stats.items()},
            dict(self._provider_status),
        )
        self._sub_ids.clear()
        self._complete.clear()
        try:
            await self._resubscribe(socket)
            deadline = asyncio.get_running_loop().time() + self.handover_timeout
            while len(self._complete) < len(self._subscriptions):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise StreamStaleError("Replacement snapshot boundary timed out")
                raw = await asyncio.wait_for(socket.recv(), timeout=remaining)
                if self._handle(self._decode(raw)) != "continue":
                    raise StreamProtocolError("Replacement socket ended before its snapshots")
            return cm, socket
        except Exception:  # noqa: BLE001 - restore the old socket's state
            (
                self._sub_ids,
                self._complete,
                self._books,
                self._ticks,
                self._candles,
                self._stats,
                self._provider_status,
            ) = saved
            try:
                await cm.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001 - the old socket remains authoritative
                pass
            return None

    async def run(self, *, max_restarts: int | None = None, base_delay: float | None = None) -> None:
        limit = self.max_restarts if max_restarts is None else max_restarts
        delay = self.base_delay if base_delay is None else base_delay
        failures = 0
        while not self._stop:
            try:
                await self.run_once()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - reconnect with bounded backoff
                failures += 1
                self._restarts += 1
                if failures > limit:
                    return
                await asyncio.sleep(min(delay * 2 ** (failures - 1), 30.0))
            else:
                if self._stop:
                    return
                await asyncio.sleep(delay)

    @staticmethod
    def _decode(raw: Any) -> Mapping[str, Any]:
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise StreamProtocolError("Market stream frame is not UTF-8") from exc
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise StreamProtocolError("Market stream frame is not JSON") from exc
        if not isinstance(frame, Mapping) or not isinstance(frame.get("op"), str):
            raise StreamProtocolError("Market stream frame has no operation")
        return frame

    def _handle(self, frame: Mapping[str, Any]) -> str:
        op = frame["op"]
        if op == "sub_ok":
            sub = frame.get("sub")
            subscription_id = frame.get("id")
            if not isinstance(sub, str) or not isinstance(subscription_id, int):
                raise StreamProtocolError("sub_ok has no subscription identity")
            self._sub_ids[sub] = subscription_id
            if frame.get("snapshotBoundary") is not True:
                self._complete.add(subscription_id)
        elif op == "events":
            self._events(frame)
        elif op == "snapshot_end":
            subscription_id = frame.get("id")
            if isinstance(subscription_id, int):
                self._complete.add(subscription_id)
        elif op == "sub_err":
            error = frame.get("error")
            reason = error.get("reason") if isinstance(error, Mapping) else None
            raise StreamProtocolError(f"Subscription rejected: {reason or 'unknown reason'}")
        elif op == "end":
            subscription_id = frame.get("id")
            if isinstance(subscription_id, int):
                self._complete.discard(subscription_id)
            return "end"
        elif op == "draining":
            self._draining = True
            return "drain"
        elif op == "res":
            self._resolve(frame, error=None)
        elif op == "err":
            error = frame.get("error")
            reason = error.get("message") if isinstance(error, Mapping) else None
            self._resolve(
                frame,
                error=StreamProtocolError(f"Market stream request failed: {reason or 'unknown'}"),
            )
        return "continue"

    def _resolve(self, frame: Mapping[str, Any], *, error: Exception | None) -> None:
        request_id = frame.get("id")
        future = self._pending.get(request_id) if isinstance(request_id, int) else None
        if future is None or future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(frame.get("result"))

    def _events(self, frame: Mapping[str, Any]) -> None:
        sub = frame.get("sub")
        events = frame.get("events")
        if not isinstance(sub, str) or not isinstance(events, list):
            raise StreamProtocolError("events frame has no subscription or events")
        for event in events:
            if not isinstance(event, Mapping) or not isinstance(event.get("type"), str):
                raise StreamProtocolError("Market event has no type")
            kind = event["type"]
            if kind == "tick":
                tick = self._tick(event)
                self._ticks[(tick.provider, tick.symbol, tick.kind)] = tick
            elif kind == "book":
                book = self._book(event)
                self._books[(book.provider, book.symbol)] = book
            elif kind == "trade":
                trade = self._trade(event)
                self._trades[(trade.provider, trade.symbol, trade.trade_id)] = trade
            elif kind == "candle":
                candle = self._candle(event)
                self._candles[
                    (candle.provider, candle.symbol, candle.interval, candle.open_time)
                ] = candle
            elif kind == "marketStats":
                self._market_stats(event)
            elif kind == "providerStatus":
                provider = event.get("provider")
                state = event.get("state")
                if isinstance(provider, str) and isinstance(state, str):
                    self._provider_status[provider] = state

    @staticmethod
    def _identity(event: Mapping[str, Any]) -> tuple[str, str]:
        provider = event.get("provider")
        symbol = event.get("symbol")
        if not isinstance(provider, str) or not isinstance(symbol, str):
            raise StreamProtocolError("Market event has no provider or symbol")
        return provider, symbol

    @staticmethod
    def _time(event: Mapping[str, Any], key: str = "time") -> int:
        value = event.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise StreamProtocolError(f"Market event has no integer {key}")
        return value

    @staticmethod
    def _received(event: Mapping[str, Any]) -> str | None:
        value = event.get("receivedAt")
        return value if isinstance(value, str) else None

    def _tick(self, event: Mapping[str, Any]) -> Tick:
        provider, symbol = self._identity(event)
        kind = event.get("kind")
        if kind not in ("mark", "mid", "last"):
            raise StreamProtocolError("tick has no recognized kind")
        return Tick(
            provider=provider,
            symbol=symbol,
            kind=kind,
            price=to_decimal(event.get("price"), "tick.price"),
            time=self._time(event),
            received_at=self._received(event),
        )

    def _book(self, event: Mapping[str, Any]) -> Book:
        provider, symbol = self._identity(event)
        return Book(
            provider=provider,
            symbol=symbol,
            time=self._time(event),
            bids=self._levels(event.get("bids")),
            asks=self._levels(event.get("asks")),
            received_at=self._received(event),
        )

    @staticmethod
    def _levels(value: Any) -> tuple[BookLevel, ...]:
        if not isinstance(value, list):
            raise StreamProtocolError("book side is not an array")
        levels = []
        for level in value:
            if not isinstance(level, Mapping):
                raise StreamProtocolError("book level is not an object")
            count = level.get("n")
            levels.append(
                BookLevel(
                    price=to_decimal(level.get("px"), "book.px"),
                    size=to_decimal(level.get("sz"), "book.sz"),
                    count=count if isinstance(count, int) and not isinstance(count, bool) else None,
                )
            )
        return tuple(levels)

    def _trade(self, event: Mapping[str, Any]) -> Trade:
        provider, symbol = self._identity(event)
        trade_id = event.get("tradeId")
        if not isinstance(trade_id, str):
            raise StreamProtocolError("trade has no tradeId")
        side = event.get("side")
        if side not in ("buy", "sell"):
            raise StreamProtocolError("trade has no recognized side")
        return Trade(
            provider=provider,
            symbol=symbol,
            trade_id=trade_id,
            side=side,
            price=to_decimal(event.get("price"), "trade.price"),
            size=to_decimal(event.get("size"), "trade.size"),
            time=self._time(event),
            received_at=self._received(event),
        )

    def _candle(self, event: Mapping[str, Any]) -> Candle:
        provider, symbol = self._identity(event)
        interval = event.get("interval")
        if not isinstance(interval, str):
            raise StreamProtocolError("candle has no interval")
        trades = event.get("trades")
        quote_volume = event.get("quoteVolume")
        return Candle(
            provider=provider,
            symbol=symbol,
            interval=interval,
            open_time=self._time(event, "openTime"),
            close_time=self._time(event, "closeTime"),
            open=to_decimal(event.get("open"), "candle.open"),
            high=to_decimal(event.get("high"), "candle.high"),
            low=to_decimal(event.get("low"), "candle.low"),
            close=to_decimal(event.get("close"), "candle.close"),
            volume=to_decimal(event.get("volume"), "candle.volume"),
            quote_volume=to_decimal(quote_volume, "candle.quoteVolume")
            if quote_volume is not None
            else None,
            trades=trades if isinstance(trades, int) and not isinstance(trades, bool) else None,
            is_final=event.get("isFinal") is True,
            received_at=self._received(event),
        )

    def _market_stats(self, event: Mapping[str, Any]) -> None:
        provider, symbol = self._identity(event)
        stats = self._stats.setdefault((provider, symbol), {})
        for key, value in event.items():
            if key in ("type", "provider", "symbol", "time", "receivedAt"):
                continue
            stats[key] = value


__all__ = [
    "Book",
    "BookLevel",
    "Candle",
    "MarketStream",
    "MarketStreamHealth",
    "Subscription",
    "Tick",
    "Trade",
    "subscription_frame",
]
