import asyncio
from decimal import Decimal

import pytest

from connectors.myfundedperpetuals.config import MARKET_STREAM_URL
from connectors.myfundedperpetuals.market_stream import (
    MarketStream,
    subscription_frame,
)
from connectors.myfundedperpetuals.models import StreamProtocolError, StreamStaleError
from connectors.myfundedperpetuals.tests.fixtures import (
    BlockingSocket,
    FailingSocket,
    FakeConnect,
    FakeSocket,
)


def run(coro):
    return asyncio.run(coro)


def sub_ok(subscription_id: int = 1, sub: str = "s1") -> dict:
    return {"op": "sub_ok", "id": subscription_id, "sub": sub, "snapshotBoundary": True}


def events(sub: str, *items: dict) -> dict:
    return {"op": "events", "sub": sub, "events": list(items)}


def book(price: str, size: str = "2", count: int | None = 3) -> dict:
    level = {"px": price, "sz": size}
    if count is not None:
        level["n"] = count
    return {
        "type": "book",
        "provider": "binance",
        "symbol": "BTCUSDT",
        "time": 1700000000000,
        "bids": [level],
        "asks": [],
        "receivedAt": "2026-11-11T00:00:00Z",
    }


def test_subscription_frame_validation():
    assert subscription_frame(1, "status")["payload"] == {}
    with pytest.raises(ValueError, match="no symbols"):
        subscription_frame(1, "status", symbols=("BTCUSDT",))
    with pytest.raises(ValueError, match="1-32"):
        subscription_frame(1, "ticks")
    with pytest.raises(ValueError, match="1-32"):
        subscription_frame(1, "ticks", symbols=tuple(f"S{i}" for i in range(33)))
    with pytest.raises(ValueError, match="at most 6"):
        subscription_frame(
            1, "ticks", symbols=("BTCUSDT",), providers=tuple(f"p{i}" for i in range(7))
        )
    with pytest.raises(ValueError, match="intervals"):
        subscription_frame(1, "candles", symbols=("BTCUSDT",))
    with pytest.raises(ValueError, match="Unsupported candle intervals"):
        subscription_frame(1, "candles", symbols=("BTCUSDT",), intervals=("2s",))
    frame = subscription_frame(
        4, "candles", symbols=("BTCUSDT",), providers=("binance",), intervals=("1m",), history_limit=0
    )
    assert frame == {
        "op": "sub",
        "id": 4,
        "channel": "candles",
        "payload": {
            "symbols": ["BTCUSDT"],
            "providers": ["binance"],
            "intervals": ["1m"],
            "historyLimit": 0,
        },
    }


def test_public_socket_receives_no_credentials():
    connect = FakeConnect([FakeSocket([sub_ok(), {"op": "snapshot_end", "id": 1}])])
    stream = MarketStream(connect=connect)

    async def scenario():
        await stream.subscribe("ticks", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()

    run(scenario())
    url, kwargs = connect.calls[0]
    assert url == MARKET_STREAM_URL
    assert "headers" not in kwargs
    assert "additional_headers" not in kwargs


def test_book_snapshot_replaces_previous_state():
    frames = [
        sub_ok(),
        events("s1", book("1")),
        {"op": "snapshot_end", "id": 1},
        events("s1", book("0.5", count=None)),
    ]
    stream = MarketStream(connect=FakeConnect([FakeSocket(frames)]))

    async def scenario():
        await stream.subscribe("books", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()

    run(scenario())
    snapshot = stream.book("binance", "BTCUSDT")
    assert snapshot is not None
    assert snapshot.bids[0].price == Decimal("0.5")
    assert snapshot.bids[0].count is None
    assert stream.health.complete_subscriptions == (1,)


def test_market_stats_patch_preserves_and_clears_fields():
    frames = [
        sub_ok(),
        events(
            "s1",
            {
                "type": "marketStats",
                "provider": "binance",
                "symbol": "BTCUSDT",
                "time": 1,
                "markPx": 100,
                "fundingRate": 0.1,
            },
        ),
        events(
            "s1",
            {
                "type": "marketStats",
                "provider": "binance",
                "symbol": "BTCUSDT",
                "time": 2,
                "fundingRate": None,
                "openInterestUsd": 5,
            },
        ),
    ]
    stream = MarketStream(connect=FakeConnect([FakeSocket(frames)]))

    async def scenario():
        await stream.subscribe("marketStats", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()

    run(scenario())
    stats = stream.market_stats("binance", "BTCUSDT")
    assert stats["markPx"] == 100
    assert stats["fundingRate"] is None
    assert stats["openInterestUsd"] == 5


def test_candle_updates_replace_by_open_time():
    def candle(close: str) -> dict:
        return {
            "type": "candle",
            "provider": "binance",
            "symbol": "BTCUSDT",
            "interval": "1m",
            "openTime": 1700000000000,
            "closeTime": 1700000060000,
            "open": "1",
            "high": "2",
            "low": "0.5",
            "close": close,
            "volume": "10",
            "isFinal": False,
        }

    frames = [sub_ok(), events("s1", candle("1.5")), events("s1", candle("1.7"))]
    stream = MarketStream(connect=FakeConnect([FakeSocket(frames)]))

    async def scenario():
        await stream.subscribe("candles", symbols=("BTCUSDT",), intervals=("1m",))
        await stream.run_once()

    run(scenario())
    stored = stream.candle("binance", "BTCUSDT", "1m", 1700000000000)
    assert stored is not None
    assert stored.close == Decimal("1.7")
    assert len(stream.candles) == 1


def test_overlapping_trade_replay_is_deduplicated():
    trade = {
        "type": "trade",
        "provider": "binance",
        "symbol": "BTCUSDT",
        "tradeId": "t-1",
        "side": "buy",
        "price": "100",
        "size": "0.5",
        "time": 1,
    }
    frames = [sub_ok(), events("s1", trade), events("s1", trade)]
    stream = MarketStream(connect=FakeConnect([FakeSocket(frames)]))

    async def scenario():
        await stream.subscribe("trades", symbols=("BTCUSDT",))
        await stream.run_once()

    run(scenario())
    assert len(stream.trades) == 1


def test_reconnect_resubscribes_and_rebuilds_books():
    first = FakeSocket([sub_ok(), events("s1", book("1"))])
    second = FakeSocket([sub_ok(), events("s1", book("2"))])
    connect = FakeConnect([first, second])
    stream = MarketStream(connect=connect)

    async def scenario():
        await stream.subscribe("books", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()
        await stream.run_once()

    run(scenario())
    assert [frame["op"] for frame in second.sent] == ["sub"]
    snapshot = stream.book("binance", "BTCUSDT")
    assert snapshot is not None
    assert snapshot.bids[0].price == Decimal("2")


def test_draining_hands_over_after_replacement_snapshots():
    first = FakeSocket([sub_ok(1, "s1"), events("s1", book("1")), {"op": "draining"}])
    second = FakeSocket(
        [sub_ok(1, "s2"), events("s2", book("2")), {"op": "snapshot_end", "id": 1}]
    )
    connect = FakeConnect([first, second])
    stream = MarketStream(connect=connect)

    async def scenario():
        await stream.subscribe("books", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()

    run(scenario())
    assert first.closed is True
    assert second.closed is True
    assert stream.health.draining is False
    snapshot = stream.book("binance", "BTCUSDT")
    assert snapshot is not None
    assert snapshot.bids[0].price == Decimal("2")


def test_draining_keeps_old_socket_when_replacement_fails():
    first = FakeSocket(
        [sub_ok(1, "s1"), events("s1", book("1")), {"op": "draining"}, events("s1", book("3"))]
    )
    connect = FakeConnect([first, FailingSocket()])
    stream = MarketStream(connect=connect)

    async def scenario():
        await stream.subscribe("books", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()

    run(scenario())
    assert first.closed is True
    assert stream.health.draining is True
    snapshot = stream.book("binance", "BTCUSDT")
    assert snapshot is not None
    assert snapshot.bids[0].price == Decimal("3")


def test_draining_replacement_timeout_keeps_old_socket():
    first = FakeSocket(
        [sub_ok(1, "s1"), events("s1", book("1")), {"op": "draining"}, events("s1", book("4"))]
    )
    connect = FakeConnect([first, BlockingSocket()])
    stream = MarketStream(connect=connect, handover_timeout=0.01)

    async def scenario():
        await stream.subscribe("books", symbols=("BTCUSDT",), providers=("binance",))
        await stream.run_once()

    run(scenario())
    assert stream.health.draining is True
    snapshot = stream.book("binance", "BTCUSDT")
    assert snapshot is not None
    assert snapshot.bids[0].price == Decimal("4")


def test_silent_market_socket_is_stale():
    stream = MarketStream(connect=FakeConnect([BlockingSocket()]), idle_timeout=0.01)
    with pytest.raises(StreamStaleError):
        run(stream.run_once())


def test_candles_history_request_resolves_result():
    candle_event = {
        "type": "candle",
        "provider": "binance",
        "symbol": "BTCUSDT",
        "interval": "1m",
        "openTime": 1700000000000,
        "closeTime": 1700000060000,
        "open": "1",
        "high": "2",
        "low": "0.5",
        "close": "1.5",
        "volume": "10",
        "isFinal": True,
    }
    socket = FakeSocket()
    stream = MarketStream(connect=FakeConnect([socket]))

    async def scenario():
        stream._connected = True
        stream._active_socket = socket
        task = asyncio.create_task(
            stream.fetch_candles_history(
                provider="binance", symbol="BTCUSDT", interval="1m", limit=10
            )
        )
        await asyncio.sleep(0)
        request = socket.sent[0]
        assert request["method"] == "candles.history"
        stream._handle({"op": "res", "id": request["id"], "result": [candle_event]})
        return await task

    candles = run(scenario())
    assert len(candles) == 1
    assert candles[0].close == Decimal("1.5")
    assert candles[0].is_final is True


def test_subscription_error_is_surfaced():
    stream = MarketStream(
        connect=FakeConnect(
            [FakeSocket([{"op": "sub_err", "id": 1, "error": {"reason": "bad filter"}}])]
        )
    )

    async def scenario():
        await stream.run_once()

    with pytest.raises(StreamProtocolError, match="bad filter"):
        run(scenario())
