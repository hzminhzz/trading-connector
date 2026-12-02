"""Typed Propr native snapshots; opaque IDs and Decimal values survive mapping."""
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum


class OrderStatus(str, Enum):
    PENDING = "pending"
    OPEN = "open"
    PARTIAL = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


def finite_decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("Invalid provider decimal")
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError("Invalid provider decimal") from exc
    if not result.is_finite():
        raise ValueError("Provider decimal must be finite")
    digits = result.as_tuple().digits
    exponent = result.as_tuple().exponent
    if not isinstance(exponent, int) or len(digits) > 256 or abs(exponent) > 1000:
        raise ValueError("Provider decimal exceeds bounded precision or exponent")
    return result


def exact_decimal_sum(*values: Decimal) -> Decimal:
    """Preserve monetary wire precision through provider-derived sums."""
    with localcontext() as context:
        context.prec = max(28, sum(len(value.as_tuple().digits) for value in values) + 4)
        return sum(values, Decimal(0))


@dataclass(frozen=True)
class Order:
    id: str
    intent_id: str | None
    asset: str
    side: str
    position_side: str
    status: OrderStatus
    quantity: Decimal
    filled: Decimal
    average_price: Decimal | None = None
    account_id: str | None = None
    position_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    reduce_only: bool | None = None
    order_type: str | None = None
    fee_paid: Decimal | None = None

    def __post_init__(self):
        if not self.id or not self.asset:
            raise ValueError("Missing order identity")
        if not self.quantity.is_finite() or not self.filled.is_finite():
            raise ValueError("Invalid order numeric state")
        if self.quantity <= 0 or self.filled < 0 or self.filled > self.quantity:
            raise ValueError("Invalid order quantity/fill")
        if self.side not in ("buy", "sell") or self.position_side not in ("long", "short"):
            raise ValueError("Invalid order side")


@dataclass(frozen=True)
class Position:
    id: str
    asset: str
    side: str
    quantity: Decimal
    leverage: Decimal | None = None
    margin_mode: str | None = None
    account_id: str | None = None
    status: str | None = None
    entry_price: Decimal | None = None
    mark_price: Decimal | None = None
    liquidation_price: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    margin_used: Decimal | None = None
    created_at: str | None = None
    updated_at: str | None = None

    def __post_init__(self):
        if not self.id or not self.asset or self.side not in ("long", "short"):
            raise ValueError("Invalid position identity")
        if not self.quantity.is_finite() or self.quantity < 0:
            raise ValueError("Invalid position quantity")
        if self.margin_mode is not None and self.margin_mode not in ("cross", "isolated"):
            raise ValueError("Invalid margin mode")


def one_way_positions(positions):
    """Refuse hedge mode instead of silently merging separate native positions."""
    result = {}
    for position in positions:
        if position.quantity == 0 or (position.status and position.status != "open"):
            continue
        if position.asset in result:
            raise ValueError("Multiple native positions cannot be represented as one-way")
        result[position.asset] = position
    return result
