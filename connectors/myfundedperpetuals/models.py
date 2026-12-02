"""Provider-native MyFundedPerps models, Decimal parsing and structured failures."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


class MyFundedPerpetualsError(RuntimeError):
    """Base connector failure. Never carries credentials."""


class ProviderTransportError(MyFundedPerpetualsError):
    """Network failure before a trustworthy provider response."""


class ProviderHTTPError(MyFundedPerpetualsError):
    """Structured provider error envelope with redacted transport detail."""

    def __init__(
        self,
        status: int,
        *,
        code: str | None = None,
        message: str | None = None,
        request_id: str | None = None,
        details: Any = None,
        retry_after: int | None = None,
    ) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.request_id = request_id
        self.details = details
        self.retry_after = retry_after
        suffix = f" {code}" if code else ""
        super().__init__(f"Provider HTTP {status}{suffix}")


class AuthenticationError(ProviderHTTPError):
    pass


class PermissionDeniedError(ProviderHTTPError):
    pass


class NotFoundError(ProviderHTTPError):
    pass


class ConflictError(ProviderHTTPError):
    pass


class TradeRejectedError(ProviderHTTPError):
    def __init__(self, status: int, *, order_id=None, client_order_id=None, rule_id=None, **kwargs):
        self.order_id = order_id
        self.client_order_id = client_order_id
        self.rule_id = rule_id
        super().__init__(status, **kwargs)


class RateLimitedError(ProviderHTTPError):
    pass


class ProviderServerError(ProviderHTTPError):
    pass


class AccountScopeError(MyFundedPerpetualsError):
    """Provider data belongs to an account outside the configured identity."""


class MutationDenied(PermissionError):
    """Local refusal before any network request; never a provider rejection."""

    def __init__(self, message: str, prepared: Any = None) -> None:
        self.prepared = prepared
        super().__init__(message)


class AmbiguousOrderOutcome(MyFundedPerpetualsError):
    """A mutation may or may not have reached the provider. Never auto-retried."""

    def __init__(
        self,
        message: str,
        *,
        idempotency_key: str | None = None,
        client_order_id: str | None = None,
        order_id: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.idempotency_key = idempotency_key
        self.client_order_id = client_order_id
        self.order_id = order_id
        self.cause = cause
        super().__init__(message)


class StreamProtocolError(MyFundedPerpetualsError):
    """A stream frame contradicted the documented contract."""


class StreamStaleError(MyFundedPerpetualsError):
    """No inbound frame within the documented liveness window."""


def error_from_response(
    status: int, payload: Any, headers: Mapping[str, str] | None = None
) -> ProviderHTTPError:
    """Map a provider error envelope to a typed failure without leaking the body."""
    error: Mapping[str, Any] = {}
    if isinstance(payload, Mapping) and isinstance(payload.get("error"), Mapping):
        error = payload["error"]
    code = error.get("code") if isinstance(error.get("code"), str) else None
    message = error.get("message") if isinstance(error.get("message"), str) else None
    request_id = error.get("request_id")
    if not isinstance(request_id, str):
        request_id = (headers or {}).get("X-Request-Id")
    retry_after = _header_int(headers, "Retry-After")
    kwargs = {
        "code": code,
        "message": message,
        "request_id": request_id,
        "details": error.get("details"),
        "retry_after": retry_after,
    }
    if status == 401:
        return AuthenticationError(status, **kwargs)
    if status == 403:
        return PermissionDeniedError(status, **kwargs)
    if status == 404:
        return NotFoundError(status, **kwargs)
    if status == 409:
        return ConflictError(status, **kwargs)
    if status == 422:
        return TradeRejectedError(
            status,
            order_id=error.get("order_id"),
            client_order_id=error.get("client_order_id"),
            rule_id=error.get("rule_id"),
            **kwargs,
        )
    if status == 429:
        return RateLimitedError(status, **kwargs)
    if status >= 500:
        return ProviderServerError(status, **kwargs)
    return ProviderHTTPError(status, **kwargs)


def _header_int(headers: Mapping[str, str] | None, name: str) -> int | None:
    value = (headers or {}).get(name)
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def to_decimal(value: Any, name: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError(f"{name} is not a decimal")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} is not a decimal") from None
    if not result.is_finite():
        raise ValueError(f"{name} is not a decimal")
    return result


def optional_decimal(value: Any, name: str) -> Decimal | None:
    return None if value is None else to_decimal(value, name)


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} is not an object")
    return value


def _text(payload: Mapping[str, Any], key: str, name: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name}.{key} is missing")
    return value


def _optional_text(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) else None


def _integer(payload: Mapping[str, Any], key: str, name: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}.{key} is not an integer")
    return value


def _optional_integer(payload: Mapping[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


@dataclass(frozen=True)
class PageCursor:
    """Opaque provider cursor bound to the query that produced it."""

    value: str
    scope: str


@dataclass(frozen=True)
class Page:
    items: tuple[Any, ...]
    has_more: bool
    next_cursor: PageCursor | None
    scope: str


@dataclass(frozen=True)
class Market:
    market_id: str
    provider: str
    symbol: str
    coin: str
    size_decimals: int
    max_leverage: Decimal
    tick_size: Decimal
    size_step: Decimal
    min_size: Decimal
    min_notional: Decimal
    default_venue: bool
    contract_size: Decimal
    market_type: str | None = None
    category: str | None = None
    trading_enabled: bool | None = None
    reduce_only: bool | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Market:
        payload = _mapping(payload, "market")
        return cls(
            market_id=_text(payload, "market_id", "market"),
            provider=_text(payload, "provider", "market"),
            symbol=_text(payload, "symbol", "market"),
            coin=_text(payload, "coin", "market"),
            size_decimals=_integer(payload, "size_decimals", "market"),
            max_leverage=to_decimal(payload.get("max_leverage"), "market.max_leverage"),
            tick_size=to_decimal(payload.get("tick_size"), "market.tick_size"),
            size_step=to_decimal(payload.get("size_step"), "market.size_step"),
            min_size=to_decimal(payload.get("min_size"), "market.min_size"),
            min_notional=to_decimal(payload.get("min_notional"), "market.min_notional"),
            default_venue=payload.get("default_venue") is True,
            contract_size=to_decimal(payload.get("contract_size"), "market.contract_size"),
            market_type=_optional_text(payload, "market_type"),
            category=_optional_text(payload, "category"),
            trading_enabled=payload.get("trading_enabled")
            if isinstance(payload.get("trading_enabled"), bool)
            else None,
            reduce_only=payload.get("reduce_only")
            if isinstance(payload.get("reduce_only"), bool)
            else None,
            raw=payload,
        )


@dataclass(frozen=True)
class Quote:
    market_id: str
    provider: str
    symbol: str
    coin: str
    bid: Decimal | None
    ask: Decimal | None
    mid: Decimal | None
    time: int
    fillable: bool | None = None
    unfillable_reason: str | None = None
    requested_side: str | None = None
    requested_size: Decimal | None = None
    reference_price: Decimal | None = None
    reference_kind: str | None = None
    reference_time: int | None = None
    estimated_fill_price: Decimal | None = None
    worst_price: Decimal | None = None
    estimated_notional: Decimal | None = None
    estimated_fee: Decimal | None = None
    fee_bps: Decimal | None = None
    slippage_bps: Decimal | None = None
    levels_consumed: int | None = None
    depth: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Quote:
        payload = _mapping(payload, "quote")
        return cls(
            market_id=_text(payload, "market_id", "quote"),
            provider=_text(payload, "provider", "quote"),
            symbol=_text(payload, "symbol", "quote"),
            coin=_text(payload, "coin", "quote"),
            bid=optional_decimal(payload.get("bid"), "quote.bid"),
            ask=optional_decimal(payload.get("ask"), "quote.ask"),
            mid=optional_decimal(payload.get("mid"), "quote.mid"),
            time=_integer(payload, "time", "quote"),
            fillable=payload.get("fillable")
            if isinstance(payload.get("fillable"), bool)
            else None,
            unfillable_reason=_optional_text(payload, "unfillable_reason"),
            requested_side=_optional_text(payload, "requested_side"),
            requested_size=optional_decimal(payload.get("requested_size"), "quote.requested_size"),
            reference_price=optional_decimal(
                payload.get("reference_price"), "quote.reference_price"
            ),
            reference_kind=_optional_text(payload, "reference_kind"),
            reference_time=_optional_integer(payload, "reference_time"),
            estimated_fill_price=optional_decimal(
                payload.get("estimated_fill_price"), "quote.estimated_fill_price"
            ),
            worst_price=optional_decimal(payload.get("worst_price"), "quote.worst_price"),
            estimated_notional=optional_decimal(
                payload.get("estimated_notional"), "quote.estimated_notional"
            ),
            estimated_fee=optional_decimal(payload.get("estimated_fee"), "quote.estimated_fee"),
            fee_bps=optional_decimal(payload.get("fee_bps"), "quote.fee_bps"),
            # Documented in the guides but absent from the OpenAPI Quote schema.
            slippage_bps=optional_decimal(payload.get("slippage_bps"), "quote.slippage_bps"),
            levels_consumed=_optional_integer(payload, "levels_consumed"),
            depth=_optional_text(payload, "depth"),
            raw=payload,
        )


@dataclass(frozen=True)
class AccountRisk:
    observed_at: int
    marks_complete: bool
    missing_markets: tuple[str, ...]
    equity: Decimal | None
    unrealized_pnl: Decimal | None
    margin_used: Decimal
    available_balance: Decimal
    gross_exposure: Decimal | None
    daily_loss_floor: Decimal | None
    max_drawdown_floor: Decimal | None
    daily_loss_room: Decimal | None
    max_drawdown_room: Decimal | None
    remaining_profit: Decimal | None
    remaining_profit_equity: Decimal | None
    requirements: Mapping[str, Any]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> AccountRisk:
        payload = _mapping(payload, "risk")
        requirements = payload.get("requirements")
        missing = payload.get("missing_markets")
        if not isinstance(missing, list) or not all(isinstance(m, str) for m in missing):
            raise ValueError("risk.missing_markets is not a string array")
        return cls(
            observed_at=_integer(payload, "observed_at", "risk"),
            marks_complete=payload.get("marks_complete") is True,
            missing_markets=tuple(missing),
            equity=optional_decimal(payload.get("equity"), "risk.equity"),
            unrealized_pnl=optional_decimal(payload.get("unrealized_pnl"), "risk.unrealized_pnl"),
            margin_used=to_decimal(payload.get("margin_used"), "risk.margin_used"),
            available_balance=to_decimal(
                payload.get("available_balance"), "risk.available_balance"
            ),
            gross_exposure=optional_decimal(payload.get("gross_exposure"), "risk.gross_exposure"),
            daily_loss_floor=optional_decimal(
                payload.get("daily_loss_floor"), "risk.daily_loss_floor"
            ),
            max_drawdown_floor=optional_decimal(
                payload.get("max_drawdown_floor"), "risk.max_drawdown_floor"
            ),
            daily_loss_room=optional_decimal(
                payload.get("daily_loss_room"), "risk.daily_loss_room"
            ),
            max_drawdown_room=optional_decimal(
                payload.get("max_drawdown_room"), "risk.max_drawdown_room"
            ),
            remaining_profit=optional_decimal(
                payload.get("remaining_profit"), "risk.remaining_profit"
            ),
            remaining_profit_equity=optional_decimal(
                payload.get("remaining_profit_equity"), "risk.remaining_profit_equity"
            ),
            requirements=requirements if isinstance(requirements, Mapping) else {},
            raw=payload,
        )


@dataclass(frozen=True)
class Account:
    id: str
    account_number: str
    name: str
    stage: str
    status: str
    starting_balance: Decimal
    balance: Decimal
    created_at: int
    risk: AccountRisk | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Account:
        payload = _mapping(payload, "account")
        risk = payload.get("risk")
        return cls(
            id=_text(payload, "id", "account"),
            account_number=_text(payload, "account_number", "account"),
            name=_text(payload, "name", "account"),
            stage=_text(payload, "stage", "account"),
            status=_text(payload, "status", "account"),
            starting_balance=to_decimal(
                payload.get("starting_balance"), "account.starting_balance"
            ),
            balance=to_decimal(payload.get("balance"), "account.balance"),
            created_at=_integer(payload, "created_at", "account"),
            risk=AccountRisk.from_payload(risk) if isinstance(risk, Mapping) else None,
            raw=payload,
        )


@dataclass(frozen=True)
class TradingPolicy:
    account_id: str
    observed_at: int
    advisory: bool
    status: str
    stage: str
    manual_trading_blocked: bool
    opening_exposure_restricted: bool
    payout_pending: bool
    copy_follower_locked: bool
    copy_scope_blocked: bool
    fee_exempt: bool
    maximum_total_notional_usd: Decimal | None
    limits: Mapping[str, Any]
    account_rules: tuple[Mapping[str, Any], ...]
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> TradingPolicy:
        payload = _mapping(payload, "policy")
        limits = payload.get("limits")
        rules = payload.get("account_rules")
        return cls(
            account_id=_text(payload, "account_id", "policy"),
            observed_at=_integer(payload, "observed_at", "policy"),
            advisory=payload.get("advisory") is True,
            status=_text(payload, "status", "policy"),
            stage=_text(payload, "stage", "policy"),
            manual_trading_blocked=payload.get("manual_trading_blocked") is True,
            opening_exposure_restricted=payload.get("opening_exposure_restricted") is True,
            payout_pending=payload.get("payout_pending") is True,
            copy_follower_locked=payload.get("copy_follower_locked") is True,
            copy_scope_blocked=payload.get("copy_scope_blocked") is True,
            fee_exempt=payload.get("fee_exempt") is True,
            maximum_total_notional_usd=optional_decimal(
                payload.get("maximum_total_notional_usd"),
                "policy.maximum_total_notional_usd",
            ),
            limits=limits if isinstance(limits, Mapping) else {},
            account_rules=tuple(r for r in rules if isinstance(r, Mapping))
            if isinstance(rules, list)
            else (),
            raw=payload,
        )


@dataclass(frozen=True)
class Position:
    id: str
    account_id: str
    market_id: str
    provider: str
    symbol: str
    coin: str
    side: str
    size: Decimal
    entry_price: Decimal
    leverage: Decimal
    margin_mode: str
    isolated_margin_extra: Decimal
    status: str
    opened_at: int
    liquidation_price: Decimal | None = None
    closed_at: int | None = None
    size_decimals: int | None = None
    exit_price: Decimal | None = None
    realized_pnl: Decimal | None = None
    fees: Decimal | None = None
    funding: Decimal | None = None
    close_reason: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Position:
        payload = _mapping(payload, "position")
        return cls(
            id=_text(payload, "id", "position"),
            account_id=_text(payload, "account_id", "position"),
            market_id=_text(payload, "market_id", "position"),
            provider=_text(payload, "provider", "position"),
            symbol=_text(payload, "symbol", "position"),
            coin=_text(payload, "coin", "position"),
            side=_text(payload, "side", "position"),
            size=to_decimal(payload.get("size"), "position.size"),
            entry_price=to_decimal(payload.get("entry_price"), "position.entry_price"),
            leverage=to_decimal(payload.get("leverage"), "position.leverage"),
            margin_mode=_text(payload, "margin_mode", "position"),
            isolated_margin_extra=to_decimal(
                payload.get("isolated_margin_extra"), "position.isolated_margin_extra"
            ),
            status=_text(payload, "status", "position"),
            opened_at=_integer(payload, "opened_at", "position"),
            liquidation_price=optional_decimal(
                payload.get("liquidation_price"), "position.liquidation_price"
            ),
            closed_at=_optional_integer(payload, "closed_at"),
            size_decimals=_optional_integer(payload, "size_decimals"),
            exit_price=optional_decimal(payload.get("exit_price"), "position.exit_price"),
            realized_pnl=optional_decimal(payload.get("realized_pnl"), "position.realized_pnl"),
            fees=optional_decimal(payload.get("fees"), "position.fees"),
            funding=optional_decimal(payload.get("funding"), "position.funding"),
            close_reason=_optional_text(payload, "close_reason"),
            raw=payload,
        )


@dataclass(frozen=True)
class Order:
    id: str
    account_id: str
    market_id: str
    provider: str
    symbol: str
    coin: str
    type: str
    mode: str
    side: str
    size: Decimal
    expected_price: Decimal
    leverage: Decimal
    margin_mode: str
    reduce_only: bool
    status: str
    requested_at: int
    client_order_id: str | None = None
    initial_size: Decimal | None = None
    filled_size: Decimal | None = None
    fill_price: Decimal | None = None
    trigger_price: Decimal | None = None
    limit_price: Decimal | None = None
    notional: Decimal | None = None
    fee: Decimal | None = None
    realized_pnl: Decimal | None = None
    time_in_force: str | None = None
    gtd_expires_at: int | None = None
    reject_reason: str | None = None
    reject_rule_id: str | None = None
    cancel_reason: str | None = None
    cancel_requested_at: int | None = None
    position_side_after: str | None = None
    position_size_after: Decimal | None = None
    partial_fill_root_order_id: str | None = None
    parent_order_id: str | None = None
    settled_at: int | None = None
    canceled_at: int | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Order:
        payload = _mapping(payload, "order")
        return cls(
            id=_text(payload, "id", "order"),
            account_id=_text(payload, "account_id", "order"),
            market_id=_text(payload, "market_id", "order"),
            provider=_text(payload, "provider", "order"),
            symbol=_text(payload, "symbol", "order"),
            coin=_text(payload, "coin", "order"),
            type=_text(payload, "type", "order"),
            mode=_text(payload, "mode", "order"),
            side=_text(payload, "side", "order"),
            size=to_decimal(payload.get("size"), "order.size"),
            expected_price=to_decimal(payload.get("expected_price"), "order.expected_price"),
            leverage=to_decimal(payload.get("leverage"), "order.leverage"),
            margin_mode=_text(payload, "margin_mode", "order"),
            reduce_only=payload.get("reduce_only") is True,
            status=_text(payload, "status", "order"),
            requested_at=_integer(payload, "requested_at", "order"),
            client_order_id=_optional_text(payload, "client_order_id"),
            initial_size=optional_decimal(payload.get("initial_size"), "order.initial_size"),
            filled_size=optional_decimal(payload.get("filled_size"), "order.filled_size"),
            fill_price=optional_decimal(payload.get("fill_price"), "order.fill_price"),
            trigger_price=optional_decimal(payload.get("trigger_price"), "order.trigger_price"),
            limit_price=optional_decimal(payload.get("limit_price"), "order.limit_price"),
            notional=optional_decimal(payload.get("notional"), "order.notional"),
            fee=optional_decimal(payload.get("fee"), "order.fee"),
            realized_pnl=optional_decimal(payload.get("realized_pnl"), "order.realized_pnl"),
            time_in_force=_optional_text(payload, "time_in_force"),
            gtd_expires_at=_optional_integer(payload, "gtd_expires_at"),
            reject_reason=_optional_text(payload, "reject_reason"),
            reject_rule_id=_optional_text(payload, "reject_rule_id"),
            cancel_reason=_optional_text(payload, "cancel_reason"),
            cancel_requested_at=_optional_integer(payload, "cancel_requested_at"),
            position_side_after=_optional_text(payload, "position_side_after"),
            position_size_after=optional_decimal(
                payload.get("position_size_after"), "order.position_size_after"
            ),
            partial_fill_root_order_id=_optional_text(payload, "partial_fill_root_order_id"),
            parent_order_id=_optional_text(payload, "parent_order_id"),
            settled_at=_optional_integer(payload, "settled_at"),
            canceled_at=_optional_integer(payload, "canceled_at"),
            raw=payload,
        )


@dataclass(frozen=True)
class Fill:
    """One execution. `id` is the provider fill identity, not an invented one."""

    id: str
    order_id: str
    account_id: str
    market_id: str
    symbol: str
    price: Decimal
    size: Decimal
    notional: Decimal | None
    fee: Decimal | None
    realized_pnl: Decimal | None
    time: int
    side: str | None = None
    order_type: str | None = None
    client_order_id: str | None = None
    position_side_after: str | None = None
    position_size_after: Decimal | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> Fill:
        payload = _mapping(payload, "fill")
        return cls(
            id=_text(payload, "id", "fill"),
            order_id=_text(payload, "order_id", "fill"),
            account_id=_text(payload, "account_id", "fill"),
            market_id=_text(payload, "market_id", "fill"),
            symbol=_text(payload, "symbol", "fill"),
            price=to_decimal(payload.get("price"), "fill.price"),
            size=to_decimal(payload.get("size"), "fill.size"),
            notional=optional_decimal(payload.get("notional"), "fill.notional"),
            fee=optional_decimal(payload.get("fee"), "fill.fee"),
            realized_pnl=optional_decimal(payload.get("realized_pnl"), "fill.realized_pnl"),
            time=_integer(payload, "time", "fill"),
            side=_optional_text(payload, "side"),
            order_type=_optional_text(payload, "order_type"),
            client_order_id=_optional_text(payload, "client_order_id"),
            position_side_after=_optional_text(payload, "position_side_after"),
            position_size_after=optional_decimal(
                payload.get("position_size_after"), "fill.position_size_after"
            ),
            raw=payload,
        )


def serialize_body(body: Mapping[str, Any]) -> str:
    """Emit exact JSON numeric tokens; floats are refused to prevent silent rounding."""
    return _encode(body)


def _encode(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Non-finite decimal cannot be serialized")
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        raise TypeError("Binary float would lose precision; pass a Decimal")
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, Mapping):
        return "{" + ",".join(
            f"{json.dumps(str(key))}:{_encode(item)}" for key, item in value.items()
        ) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_encode(item) for item in value) + "]"
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


@dataclass(frozen=True)
class PreparedMutation:
    """Exact wire request for a mutation that the transport will refuse to send."""

    method: str
    path: str
    headers: Mapping[str, str]
    body: Mapping[str, Any] | None

    @property
    def body_json(self) -> str | None:
        return None if self.body is None else serialize_body(self.body)


@dataclass(frozen=True)
class CancelAcknowledgment:
    """Provider acknowledgement only; it never proves the order did not fill."""

    order_id: str
    canceled: bool
    queued: bool = False

    @property
    def terminal(self) -> bool:
        return False
