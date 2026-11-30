import asyncio

import pytest

from connectors.myfundedperpetuals.account_stream import AccountStream, StreamClosed
from connectors.myfundedperpetuals.config import Environment, MyFundedPerpetualsConfig
from connectors.myfundedperpetuals.models import StreamStaleError
from connectors.myfundedperpetuals.tests.fixtures import (
    ACCOUNT,
    OTHER_ACCOUNT,
    BlockingSocket,
    FakeClient,
    FakeConnect,
    FakeSocket,
    account_payload,
    fill_payload,
    order_payload,
    position_payload,
)


def config() -> MyFundedPerpetualsConfig:
    return MyFundedPerpetualsConfig(Environment.LIVE, "fp_live_dummy", ACCOUNT)


def hello(stream_id: str = "s1", *, resumed: bool | None = None) -> dict:
    frame = {"type": "hello", "stream_id": stream_id, "environment": "live"}
    if resumed is not None:
        frame["resumed"] = resumed
    return frame


def snapshot(
    *,
    account: dict | None = None,
    orders: tuple[dict, ...] = (),
    positions: tuple[dict, ...] = (),
    latest_fill: dict | None = None,
    reason: str | None = None,
) -> dict:
    frame = {
        "type": "snapshot",
        "account": account if account is not None else account_payload(),
        "orders": list(orders),
        "positions": list(positions),
        "latest_fill": latest_fill,
    }
    if reason is not None:
        frame["reason"] = reason
    return frame


def snapshot_end(*, replay: dict | None = None) -> dict:
    frame = {"type": "snapshot_end"}
    if replay is not None:
        frame["replay"] = replay
    return frame


def event(kind: str, seq: int, **payload) -> dict:
    return {
        "type": kind,
        "seq": seq,
        "time": 1700000006000 + seq,
        "account_id": ACCOUNT,
        **payload,
    }


def run(coro):
    return asyncio.run(coro)


def stream_with(frames, client=None, **kwargs) -> tuple[AccountStream, FakeConnect]:
    connect = FakeConnect([FakeSocket(frames)])
    stream = AccountStream(config(), client or FakeClient(), connect=connect, **kwargs)
    return stream, connect


def test_snapshot_then_events_updates_working_state():
    frames = [
        hello(),
        snapshot(
            orders=(order_payload(),),
            positions=(position_payload(),),
            latest_fill={"id": "fill-0", "settled_at": 1},
        ),
        snapshot_end(),
        event("order", 1, event="filled", order=order_payload(status="filled")),
        event("fill", 2, fill=fill_payload()),
    ]
    stream, _ = stream_with(frames)

    run(stream.run_once())

    health = stream.health
    assert health.snapshot_complete is True
    assert health.reconciled is True
    assert health.account_id == ACCOUNT
    assert health.positions == 1
    assert stream.working_orders == ()
    assert stream.orders[0].status == "filled"
    assert stream.latest_fill is not None
    assert stream.latest_fill.id == "fill-1"
    assert health.last_seq == 2


def test_resume_uses_stream_identity_sequence_and_time():
    first = FakeSocket(
        [
            hello("s1"),
            snapshot(),
            snapshot_end(),
            event("order", 1, event="created", order=order_payload()),
        ]
    )
    second = FakeSocket([hello("s2", resumed=False), snapshot(), snapshot_end()])
    connect = FakeConnect([first, second])
    stream = AccountStream(config(), FakeClient(), connect=connect)

    run(stream.run_once())
    run(stream.run_once())

    url = connect.calls[1][0]
    assert "resume=s1" in url
    assert "last_seq=1" in url
    assert "since=1700000006001" in url


def test_incomplete_replay_reconciles_through_rest():
    client = FakeClient(positions=(position_payload("pos-9"),))
    frames = [
        hello("s1", resumed=False),
        snapshot(),
        snapshot_end(replay={"complete": False, "incomplete_accounts": [ACCOUNT]}),
    ]
    stream, _ = stream_with(frames, client=client)

    run(stream.run_once())

    assert "positions" in client.calls
    assert stream.health.reconciled is True
    assert [position.id for position in stream.positions] == ["pos-9"]


def test_failed_rest_recovery_remains_uncertain():
    client = FakeClient(fail=True)
    frames = [
        hello("s1", resumed=False),
        snapshot(),
        snapshot_end(replay={"complete": False, "incomplete_accounts": [ACCOUNT]}),
    ]
    stream, _ = stream_with(frames, client=client)

    run(stream.run_once())

    health = stream.health
    assert health.reconciled is False
    assert health.uncertain_reason is not None
    assert health.uncertain_reason.startswith("reconciliation_failed")


def test_reconnect_compares_fill_watermark_and_reconciles():
    first = FakeSocket(
        [
            hello("s1"),
            snapshot(latest_fill={"id": "fill-1", "settled_at": 1}),
            snapshot_end(),
        ]
    )
    second = FakeSocket(
        [
            hello("s2", resumed=False),
            snapshot(latest_fill={"id": "fill-3", "settled_at": 3}),
            snapshot_end(),
        ]
    )
    client = FakeClient(
        fills=(
            order_payload("fill-3", status="filled"),
            order_payload("fill-2", status="filled"),
            order_payload("fill-1", status="filled"),
        )
    )
    stream = AccountStream(config(), client, connect=FakeConnect([first, second]))

    run(stream.run_once())
    run(stream.run_once())

    assert "fills" in client.calls
    assert {"fill-2", "fill-3"} <= stream.fill_ids
    assert stream.health.reconciled is True
    assert stream.health.uncertain_reason is None


def test_replayed_fills_do_not_advance_recovery_watermark():
    first = FakeSocket(
        [
            hello("s1"),
            snapshot(latest_fill={"id": "fill-1", "settled_at": 1}),
            snapshot_end(),
        ]
    )
    second = FakeSocket(
        [
            hello("s2", resumed=False),
            snapshot(latest_fill={"id": "fill-4", "settled_at": 4}),
            event("fill", 2, replay=True, fill=fill_payload("fill-4")),
            snapshot_end(replay={"complete": False, "incomplete_accounts": [ACCOUNT]}),
        ]
    )
    client = FakeClient(
        fills=(
            order_payload("fill-4", status="filled"),
            order_payload("fill-3", status="filled"),
            order_payload("fill-2", status="filled"),
            order_payload("fill-1", status="filled"),
        )
    )
    stream = AccountStream(config(), client, connect=FakeConnect([first, second]))

    run(stream.run_once())
    run(stream.run_once())

    assert client.calls.count("fills") == 2
    assert {"fill-2", "fill-3"} <= stream.fill_ids
    assert {"fill-2", "fill-3"} <= {order.id for order in stream.reconciled_fills}
    assert stream.health.reconciled is True


def test_matching_fill_watermark_needs_no_fill_replay():
    first = FakeSocket(
        [
            hello("s1"),
            snapshot(latest_fill={"id": "fill-1", "settled_at": 1}),
            snapshot_end(),
        ]
    )
    second = FakeSocket(
        [
            hello("s2", resumed=False),
            snapshot(latest_fill={"id": "fill-1", "settled_at": 1}),
            snapshot_end(),
        ]
    )
    client = FakeClient()
    stream = AccountStream(config(), client, connect=FakeConnect([first, second]))

    run(stream.run_once())
    run(stream.run_once())

    assert "fills" not in client.calls
    assert stream.health.reconciled is True


def test_missing_fill_watermark_remains_uncertain():
    first = FakeSocket(
        [
            hello("s1"),
            snapshot(latest_fill={"id": "fill-1", "settled_at": 1}),
            snapshot_end(),
        ]
    )
    second = FakeSocket(
        [
            hello("s2", resumed=False),
            snapshot(latest_fill={"id": "fill-3", "settled_at": 3}),
            snapshot_end(),
        ]
    )
    client = FakeClient(fills=(order_payload("fill-3", status="filled"),))
    stream = AccountStream(config(), client, connect=FakeConnect([first, second]))

    run(stream.run_once())
    run(stream.run_once())

    assert stream.health.reconciled is False
    assert stream.health.uncertain_reason == "fill_history_incomplete"


def test_missing_snapshot_watermark_forces_fill_replay():
    first = FakeSocket(
        [
            hello("s1"),
            snapshot(latest_fill={"id": "fill-1", "settled_at": 1}),
            snapshot_end(),
        ]
    )
    second = FakeSocket(
        [hello("s2", resumed=False), snapshot(latest_fill=None), snapshot_end()]
    )
    client = FakeClient(fills=(order_payload("fill-1", status="filled"),))
    stream = AccountStream(config(), client, connect=FakeConnect([first, second]))

    run(stream.run_once())
    run(stream.run_once())

    assert "fills" in client.calls
    assert stream.health.reconciled is True


def test_duplicate_replayed_fill_is_deduplicated():
    frames = [
        hello(),
        snapshot(),
        snapshot_end(),
        event("fill", 1, fill=fill_payload()),
        event("fill", 2, fill=fill_payload()),
    ]
    stream, _ = stream_with(frames)

    run(stream.run_once())

    assert stream.fill_ids == frozenset({"fill-1"})
    assert stream.latest_fill is not None
    assert stream.latest_fill.id == "fill-1"


def test_event_for_another_account_is_ignored():
    frames = [
        hello(),
        snapshot(),
        snapshot_end(),
        {
            "type": "order",
            "event": "created",
            "seq": 1,
            "time": 1700000006001,
            "account_id": OTHER_ACCOUNT,
            "order": order_payload(account_id=OTHER_ACCOUNT),
        },
    ]
    stream, _ = stream_with(frames)

    run(stream.run_once())

    assert stream.orders == ()
    assert stream.health.reconciled is True


def test_account_removal_is_explicitly_uncertain():
    frames = [
        hello(),
        snapshot(),
        snapshot_end(),
        event("account", 1, event="removed"),
    ]
    stream, _ = stream_with(frames)

    run(stream.run_once())

    health = stream.health
    assert health.account_id is None
    assert health.reconciled is False
    assert health.uncertain_reason == "account_removed"


def test_sequence_gap_requires_reconciliation():
    client = FakeClient(fail=True)
    frames = [
        hello(),
        snapshot(),
        snapshot_end(),
        event("order", 1, event="created", order=order_payload()),
        event("order", 3, event="edited", order=order_payload()),
    ]
    stream, _ = stream_with(frames, client=client)

    run(stream.run_once())

    assert stream.health.reconciled is False
    assert stream.health.uncertain_reason is not None


def test_missing_configured_snapshot_is_uncertain():
    client = FakeClient(fail=True)
    frames = [
        hello(),
        snapshot(account=account_payload(OTHER_ACCOUNT)),
        snapshot_end(),
    ]
    stream, _ = stream_with(frames, client=client)

    run(stream.run_once())

    assert stream.account is None
    assert stream.health.reconciled is False
    assert stream.health.uncertain_reason is not None


def test_unresolved_order_is_resolved_through_rest():
    client = FakeClient(resolved=(order_payload("ord-7", status="filled"),))
    frames = [
        hello("s1", resumed=False),
        snapshot(),
        snapshot_end(replay={"complete": False, "incomplete_accounts": [ACCOUNT]}),
    ]
    stream, _ = stream_with(frames, client=client)
    stream.mark_unresolved("ord-7")

    run(stream.run_once())

    assert "order:ord-7" in client.calls
    assert [order.id for order in stream.orders] == ["ord-7"]


def test_revoked_credential_is_not_retried():
    stream = AccountStream(
        config(), FakeClient(), connect=FakeConnect([FakeSocket([StreamClosed(4001)])])
    )

    run(stream.run(max_restarts=3, base_delay=0))

    assert stream.health.uncertain_reason == "credential_rejected"
    assert stream.health.restarts == 0


def test_silent_socket_is_stale():
    stream = AccountStream(
        config(), FakeClient(), connect=FakeConnect([BlockingSocket()]), idle_timeout=0.01
    )
    with pytest.raises(StreamStaleError):
        run(stream.run_once())
