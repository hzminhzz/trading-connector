"""Authenticated MyFundedPerps account stream with bounded REST reconciliation."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol
from urllib.parse import urlencode

from websockets.exceptions import ConnectionClosed

from .config import MyFundedPerpetualsConfig
from .models import (
    Account,
    Fill,
    MyFundedPerpetualsError,
    Order,
    Page,
    PageCursor,
    Position,
    StreamProtocolError,
    StreamStaleError,
)

_TERMINAL_ORDER_STATUSES = frozenset({"filled", "rejected", "expired", "canceled"})


class StreamClosed(MyFundedPerpetualsError):
    """Documented account-stream close code; 4001 must not be retried."""

    def __init__(self, code: int | None, reason: str = "") -> None:
        self.code = code
        self.reason = reason
        super().__init__(f"Account stream closed ({code})")


def _default_connect(url: str, **kwargs: Any) -> Any:
    import websockets

    return websockets.connect(url, **kwargs)


@dataclass(frozen=True)
class ReconciliationResult:
    positions: tuple[Position, ...] = ()
    working_orders: tuple[Order, ...] = ()
    resolved_orders: tuple[Order, ...] = ()
    fills: tuple[Order, ...] = ()
    complete: bool = False
    reason: str | None = None


class _ReconciliationClient(Protocol):
    """Read-only REST capabilities required for reconciliation."""

    async def list_positions(self, *, status: str = "open") -> Page: ...
    async def list_orders(self, *, status: str | None = None) -> Page: ...
    async def get_order(self, order_id: str) -> Order: ...
    async def list_fills(self, *, limit: int = 50, cursor: PageCursor | None = None) -> Page: ...


class AccountReconciler:
    """Bounded REST recovery; a failure leaves state explicitly uncertain."""

    def __init__(self, client: _ReconciliationClient, *, max_fill_pages: int = 10) -> None:
        self.client = client
        self.max_fill_pages = max_fill_pages

    async def reconcile(
        self,
        *,
        unresolved_order_ids: tuple[str, ...] = (),
        last_fill_id: str | None = None,
    ) -> ReconciliationResult:
        try:
            positions = await self.client.list_positions(status="open")
            working = await self.client.list_orders(status="working")
            resolved = tuple(
                [await self.client.get_order(order_id) for order_id in unresolved_order_ids]
            )
            fills: list[Order] = []
            reason: str | None = None
            if last_fill_id is not None:
                found = False
                cursor = None
                for _ in range(self.max_fill_pages):
                    page = await self.client.list_fills(limit=100, cursor=cursor)
                    fills.extend(page.items)
                    if any(order.id == last_fill_id for order in page.items):
                        found = True
                        break
                    if not page.has_more:
                        break
                    cursor = page.next_cursor
                if not found:
                    reason = "fill_history_incomplete"
            return ReconciliationResult(
                positions=tuple(positions.items),
                working_orders=tuple(working.items),
                resolved_orders=resolved,
                fills=tuple(fills),
                complete=reason is None,
                reason=reason,
            )
        except Exception as exc:  # noqa: BLE001 - uncertainty must be reported, not raised
            return ReconciliationResult(
                complete=False, reason=f"reconciliation_failed:{type(exc).__name__}"
            )


@dataclass(frozen=True)
class AccountStreamHealth:
    connected: bool
    snapshot_complete: bool
    reconciled: bool
    replay_complete: bool | None
    stream_id: str | None
    last_seq: int | None
    last_frame_at: float | None
    uncertain_reason: str | None
    restarts: int
    upstream_connected: bool
    account_id: str | None
    working_orders: int
    positions: int


@dataclass
class _State:
    connected: bool = False
    snapshot_complete: bool = False
    reconciled: bool = False
    replay_complete: bool | None = None
    stream_id: str | None = None
    resumed: bool | None = None
    last_seq: int | None = None
    last_frame_at: float | None = None
    last_frame_time_ms: int | None = None
    uncertain_reason: str | None = None
    restarts: int = 0
    upstream_connected: bool = True
    account: Account | None = None
    orders: dict[str, Order] = field(default_factory=dict)
    positions: dict[str, Position] = field(default_factory=dict)
    latest_fill: Fill | None = None
    processed_fill_id: str | None = None
    recovery_watermark: str | None = None
    snapshot_latest_fill_id: str | None = None
    reconciled_fills: dict[str, Order] = field(default_factory=dict)
    # shortcut: unbounded fill dedupe set, upgrade if a multi-day stream must stay bounded
    seen_fill_ids: set[str] = field(default_factory=set)
    unresolved_order_ids: set[str] = field(default_factory=set)


class AccountStream:
    """One authenticated socket per key; never sends orders and never claims coherence."""

    def __init__(
        self,
        config: MyFundedPerpetualsConfig,
        client: _ReconciliationClient,
        *,
        connect: Callable[..., Any] | None = None,
        idle_timeout: float = 45.0,
        max_restarts: int = 3,
        base_delay: float = 1.0,
        max_fill_pages: int = 10,
    ) -> None:
        self.config = config
        self.client = client
        self.reconciler = AccountReconciler(client, max_fill_pages=max_fill_pages)
        self._connect = connect or _default_connect
        self.idle_timeout = idle_timeout
        self.max_restarts = max_restarts
        self.base_delay = base_delay
        self._state = _State()
        self._stop = False

    @property
    def health(self) -> AccountStreamHealth:
        state = self._state
        return AccountStreamHealth(
            connected=state.connected,
            snapshot_complete=state.snapshot_complete,
            reconciled=state.reconciled,
            replay_complete=state.replay_complete,
            stream_id=state.stream_id,
            last_seq=state.last_seq,
            last_frame_at=state.last_frame_at,
            uncertain_reason=state.uncertain_reason,
            restarts=state.restarts,
            upstream_connected=state.upstream_connected,
            account_id=state.account.id if state.account else None,
            working_orders=len(self.working_orders),
            positions=len(state.positions),
        )

    @property
    def account(self) -> Account | None:
        return self._state.account

    @property
    def orders(self) -> tuple[Order, ...]:
        return tuple(self._state.orders.values())

    @property
    def working_orders(self) -> tuple[Order, ...]:
        return tuple(
            order
            for order in self._state.orders.values()
            if order.status not in _TERMINAL_ORDER_STATUSES
        )

    @property
    def positions(self) -> tuple[Position, ...]:
        return tuple(self._state.positions.values())

    @property
    def latest_fill(self) -> Fill | None:
        return self._state.latest_fill

    @property
    def fill_ids(self) -> frozenset[str]:
        return frozenset(self._state.seen_fill_ids)

    @property
    def reconciled_fills(self) -> tuple[Order, ...]:
        return tuple(self._state.reconciled_fills.values())

    def mark_unresolved(self, order_id: str) -> None:
        """Track an order whose outcome must be resolved through REST before trust."""
        self._state.unresolved_order_ids.add(order_id)

    def stop(self) -> None:
        self._stop = True

    def _url(self, resume: bool) -> str:
        state = self._state
        if not resume or state.stream_id is None or state.last_seq is None:
            return self.config.account_stream_url
        query = urlencode(
            {
                "resume": state.stream_id,
                "last_seq": state.last_seq,
                "since": state.last_frame_time_ms or 0,
            }
        )
        return f"{self.config.account_stream_url}?{query}"

    @staticmethod
    def _decode(raw: Any) -> Mapping[str, Any]:
        if isinstance(raw, bytes):
            try:
                raw = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise StreamProtocolError("Account stream frame is not UTF-8") from exc
        try:
            frame = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise StreamProtocolError("Account stream frame is not JSON") from exc
        if not isinstance(frame, Mapping) or not isinstance(frame.get("type"), str):
            raise StreamProtocolError("Account stream frame has no type")
        return frame

    async def run_once(self, *, max_frames: int | None = None, resume: bool = True) -> None:
        """One connection. Reconnect policy belongs to `run` or the caller."""
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        frames = 0
        async with self._connect(
            self._url(resume),
            additional_headers=headers,
            max_size=2**23,
            ping_interval=20,
            ping_timeout=20,
        ) as socket:
            self._state.connected = True
            try:
                while not self._stop:
                    try:
                        raw = await asyncio.wait_for(socket.recv(), timeout=self.idle_timeout)
                    except asyncio.TimeoutError as exc:
                        raise StreamStaleError("No account stream frame within the liveness window") from exc
                    except StopAsyncIteration:
                        break
                    except ConnectionClosed as exc:
                        raise StreamClosed(exc.code, exc.reason) from exc
                    self._state.last_frame_at = time.monotonic()
                    if not await self._handle(self._decode(raw)):
                        break
                    frames += 1
                    if max_frames is not None and frames >= max_frames:
                        break
            finally:
                self._state.connected = False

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
            except StreamClosed as exc:
                if exc.code == 4001:
                    self._uncertain("credential_rejected")
                    return
                if exc.code == 4008:
                    self._state.stream_id = None
                    self._state.last_seq = None
                failures += 1
                self._state.restarts += 1
                if failures > limit:
                    self._uncertain(f"reconnect_exhausted:{type(exc).__name__}")
                    return
                await asyncio.sleep(min(delay * 2 ** (failures - 1), 30.0))
            except Exception as exc:  # noqa: BLE001 - reconnect with bounded backoff
                failures += 1
                self._state.restarts += 1
                if failures > limit:
                    self._state.reconciled = False
                    self._state.uncertain_reason = f"reconnect_exhausted:{type(exc).__name__}"
                    return
                await asyncio.sleep(min(delay * 2 ** (failures - 1), 30.0))
            else:
                if self._stop:
                    return
                await asyncio.sleep(delay)

    async def _handle(self, frame: Mapping[str, Any]) -> bool:
        kind = frame["type"]
        if kind == "hello":
            self._hello(frame)
        elif kind == "heartbeat":
            self._state.upstream_connected = frame.get("upstream_connected") is not False
        elif kind == "snapshot":
            self._snapshot(frame)
        elif kind == "snapshot_end":
            await self._snapshot_end(frame)
        elif kind == "reconnect":
            return False
        elif kind in ("order", "fill", "position", "account", "price_alert"):
            await self._event(kind, frame)
        elif kind in ("error", "notice"):
            if frame.get("code") == "accounts_truncated":
                self._uncertain("accounts_truncated")
        return True

    def _hello(self, frame: Mapping[str, Any]) -> None:
        stream_id = frame.get("stream_id")
        if not isinstance(stream_id, str) or not stream_id:
            raise StreamProtocolError("Account stream hello has no stream identity")
        resumed = frame.get("resumed")
        self._state.stream_id = stream_id
        self._state.resumed = resumed if isinstance(resumed, bool) else None
        if resumed is not True:
            self._state.last_seq = None
            self._state.snapshot_complete = False
            self._state.reconciled = False
            self._state.replay_complete = None
            # Freeze the pre-disconnect fill before replayed fills advance it.
            self._state.recovery_watermark = self._state.processed_fill_id
            self._state.snapshot_latest_fill_id = None
            self._state.orders.clear()
            self._state.positions.clear()

    def _snapshot(self, frame: Mapping[str, Any]) -> None:
        payload = frame.get("account")
        if not isinstance(payload, Mapping):
            raise StreamProtocolError("Account snapshot has no account object")
        account = Account.from_payload(payload)
        if account.id != self.config.account_id:
            return
        self._state.account = account
        orders = frame.get("orders", payload.get("orders"))
        positions = frame.get("positions", payload.get("positions"))
        if not isinstance(orders, list) or not isinstance(positions, list):
            raise StreamProtocolError("Account snapshot has no orders or positions array")
        parsed_orders = [Order.from_payload(row) for row in orders]
        parsed_positions = [Position.from_payload(row) for row in positions]
        for order in parsed_orders:
            self._require_account(order.account_id, "Snapshot order")
        for position in parsed_positions:
            self._require_account(position.account_id, "Snapshot position")
        self._state.orders = {order.id: order for order in parsed_orders}
        self._state.positions = {position.id: position for position in parsed_positions}
        latest = frame.get("latest_fill", payload.get("latest_fill"))
        if isinstance(latest, Mapping):
            fill_id = latest.get("id")
            if isinstance(fill_id, str):
                self._state.snapshot_latest_fill_id = fill_id

    async def _snapshot_end(self, frame: Mapping[str, Any]) -> None:
        self._state.snapshot_complete = True
        if self._state.account is None:
            self._uncertain("account_missing_from_snapshot")
            await self._reconcile("account_missing_from_snapshot")
            return
        replay = frame.get("replay")
        if isinstance(replay, Mapping):
            complete = replay.get("complete") is True
            incomplete = replay.get("incomplete_accounts")
            if isinstance(incomplete, list) and incomplete:
                complete = False
            self._state.replay_complete = complete
            if not complete:
                self._uncertain("replay_incomplete")
                await self._reconcile(
                    "replay_incomplete", last_fill_id=self._state.recovery_watermark
                )
                return
            self._state.processed_fill_id = (
                self._state.snapshot_latest_fill_id or self._state.processed_fill_id
            )
            self._state.recovery_watermark = None
            self._state.reconciled = True
            self._state.uncertain_reason = None
            return
        # A fresh connection carries no replay window: compare the snapshot's
        # newest fill with the last fill this client processed before the gap.
        snapshot_fill = self._state.snapshot_latest_fill_id
        watermark = self._state.recovery_watermark
        if watermark is None:
            self._state.processed_fill_id = snapshot_fill
        elif snapshot_fill is None:
            self._uncertain("fill_watermark_missing")
            await self._reconcile("fill_watermark_missing", last_fill_id=watermark)
            return
        elif snapshot_fill != watermark:
            self._uncertain("fill_watermark_mismatch")
            await self._reconcile("fill_watermark_mismatch", last_fill_id=watermark)
            return
        self._state.recovery_watermark = None
        self._state.reconciled = True
        self._state.uncertain_reason = None

    async def _event(self, kind: str, frame: Mapping[str, Any]) -> None:
        seq = frame.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            raise StreamProtocolError("Account event has no sequence number")
        if self._state.last_seq is not None and seq <= self._state.last_seq:
            return
        gap = self._state.last_seq is not None and seq != self._state.last_seq + 1
        self._state.last_seq = seq
        event_time = frame.get("time")
        if isinstance(event_time, int) and not isinstance(event_time, bool):
            self._state.last_frame_time_ms = event_time
        if kind == "price_alert":
            return
        account_id = frame.get("account_id")
        if not isinstance(account_id, str):
            raise StreamProtocolError("Account event has no account identity")
        if account_id != self.config.account_id:
            return
        if kind == "order":
            order = self._nested(frame, "order", Order.from_payload)
            self._require_account(order.account_id, "Order event")
            self._state.orders[order.id] = order
        elif kind == "fill":
            fill = self._nested(frame, "fill", Fill.from_payload)
            self._require_account(fill.account_id, "Fill event")
            if fill.id not in self._state.seen_fill_ids:
                self._state.seen_fill_ids.add(fill.id)
                self._state.latest_fill = fill
                self._state.processed_fill_id = fill.id
        elif kind == "position":
            position = self._nested(frame, "position", Position.from_payload)
            self._require_account(position.account_id, "Position event")
            if position.status == "closed":
                self._state.positions.pop(position.id, None)
            else:
                self._state.positions[position.id] = position
        elif kind == "account":
            event = frame.get("event")
            if event == "removed":
                self._state.account = None
                self._state.reconciled = False
                self._uncertain("account_removed")
                return
            account = self._nested(frame, "account", Account.from_payload)
            self._require_account(account.id, "Account event")
            self._state.account = account
        if gap:
            self._uncertain("sequence_gap")
            await self._reconcile("sequence_gap")

    def _nested(
        self, frame: Mapping[str, Any], key: str, parser: Callable[[Mapping[str, Any]], Any]
    ) -> Any:
        payload = frame.get(key)
        if not isinstance(payload, Mapping):
            raise StreamProtocolError(f"Account event has no {key} object")
        return parser(payload)

    def _require_account(self, account_id: str, what: str) -> None:
        if account_id != self.config.account_id:
            self._uncertain(f"foreign_account:{what}")
            raise StreamProtocolError(f"{what} belongs to an unconfigured account")

    def _uncertain(self, reason: str) -> None:
        self._state.reconciled = False
        self._state.uncertain_reason = reason

    async def _reconcile(self, reason: str, *, last_fill_id: str | None = None) -> None:
        result = await self.reconciler.reconcile(
            unresolved_order_ids=tuple(sorted(self._state.unresolved_order_ids)),
            last_fill_id=(
                self._state.processed_fill_id if last_fill_id is None else last_fill_id
            ),
        )
        if not result.complete:
            self._uncertain(reason if result.reason is None else result.reason)
            return
        self._state.positions = {position.id: position for position in result.positions}
        self._state.orders = {
            order.id: order for order in (*result.working_orders, *result.resolved_orders)
        }
        for order in result.fills:
            self._state.seen_fill_ids.add(order.id)
            self._state.reconciled_fills[order.id] = order
        self._state.unresolved_order_ids.clear()
        self._state.processed_fill_id = (
            self._state.snapshot_latest_fill_id or self._state.processed_fill_id
        )
        self._state.recovery_watermark = None
        self._state.reconciled = True
        self._state.uncertain_reason = None


__all__ = [
    "AccountReconciler",
    "AccountStream",
    "AccountStreamHealth",
    "MyFundedPerpetualsError",
    "ReconciliationResult",
    "StreamClosed",
]
