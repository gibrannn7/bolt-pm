"""Pure domain enumerations for BOLT-PM (zero I/O)."""

from __future__ import annotations

from enum import Enum


class ExecutionMode(str, Enum):
    PAPER = "PAPER"
    LIVE = "LIVE"


class ProtocolVersion(str, Enum):
    V1 = "V1"  # Legacy CTFExchange + token_id + USDC
    V2 = "V2"  # Protocol V2 ExchangeV3 + position_id + pUSD + EIP-712 domain v3


class MarketCategory(str, Enum):
    WEATHER = "WEATHER"
    GEOPOLITICS = "GEOPOLITICS"
    ECONOMICS = "ECONOMICS"
    FINANCE = "FINANCE"
    CRYPTO = "CRYPTO"
    OTHER = "OTHER"


class TemperatureUnit(str, Enum):
    FAHRENHEIT = "F"
    CELSIUS = "C"


class BucketBoundType(str, Enum):
    BELOW_OR_EQUAL = "BELOW_OR_EQUAL"  # (-inf, upper]
    EXACT = "EXACT"                    # [val, val]
    RANGE = "RANGE"                    # [lower, upper]
    ABOVE_OR_EQUAL = "ABOVE_OR_EQUAL"  # [lower, +inf)


class TradeSide(str, Enum):
    BUY_YES = "BUY_YES"
    BUY_NO = "BUY_NO"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    GTC = "GTC"  # Passive Maker Limit
    FAK = "FAK"  # Immediate Fill-And-Kill Taker


class OrderStatus(str, Enum):
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class PositionStatus(str, Enum):
    OPEN = "OPEN"
    SETTLED_WIN = "SETTLED_WIN"
    SETTLED_LOSS = "SETTLED_LOSS"
    CLOSED = "CLOSED"


class StrategyType(str, Enum):
    WEATHER_MAKER = "WEATHER_MAKER"
    WEATHER_METAR_LOCKIN = "WEATHER_METAR_LOCKIN"
    WEATHER_DEAD_BUCKET_NO = "WEATHER_DEAD_BUCKET_NO"
    ARB_NEGRISK_COMPLETE_SET = "ARB_NEGRISK_COMPLETE_SET"
    ARB_TERM_STRUCTURE = "ARB_TERM_STRUCTURE"


class OracleActionSignal(str, Enum):
    LOCK_IN = "LOCK-IN"
    MAKER_EDGE = "MAKER EDGE"
    WATCH = "WATCH"


class ArbType(str, Enum):
    NEGRISK_COMPLETE_SET = "NEGRISK_COMPLETE_SET"
    TERM_STRUCTURE_MONOTONICITY = "TERM_STRUCTURE_MONOTONICITY"


class GeoblockState(str, Enum):
    CLEAR = "CLEAR"
    BLOCKED = "BLOCKED"
    UNREACHABLE = "UNREACHABLE"
    UNKNOWN = "UNKNOWN"
