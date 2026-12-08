"""Pure domain entities and fee/rounding utilities for BOLT-PM (zero I/O)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from src.domain.enums import (
    BucketBoundType,
    ExecutionMode,
    MarketCategory,
    OrderStatus,
    OrderType,
    PositionStatus,
    ProtocolVersion,
    StrategyType,
    TemperatureUnit,
    TradeSide,
)

ZERO = Decimal("0")
ONE = Decimal("1")
PRICE_QUANT = Decimal("0.0001")
USD_QUANT = Decimal("0.01")
SHARES_QUANT = Decimal("0.0001")

# Polymarket December 2026 category taker fee coefficients applied to p * (1 - p):
# Weather: $0.25 / 100 shares at p=0.50 -> 0.01 * 0.5 * 0.5 = $0.0025/share -> $0.25/100 shares.
# Geopolitics: 0% taker fee.
CATEGORY_TAKER_FEE_FACTOR: dict[MarketCategory, Decimal] = {
    MarketCategory.WEATHER: Decimal("0.01"),
    MarketCategory.GEOPOLITICS: Decimal("0.00"),
    MarketCategory.ECONOMICS: Decimal("0.01"),
    MarketCategory.FINANCE: Decimal("0.01"),
    MarketCategory.CRYPTO: Decimal("0.025"),
    MarketCategory.OTHER: Decimal("0.01"),
}


def compute_taker_fee_per_share(
    price: Decimal,
    category: MarketCategory,
    fee_rate_bps: Optional[int] = None,
) -> Decimal:
    """Compute exact Polymarket taker fee per share in USD/pUSD.

    Formula: fee_per_share = factor * p * (1 - p), where factor is 0.01 for
    Weather ($0.25 per 100 shares at p=0.50), 0.00 for Geopolitics, or overridden
    explicitly by CLOB fee_rate_bps when provided (factor = fee_rate_bps / 10000).
    """
    if price <= ZERO or price >= ONE:
        return ZERO
    if fee_rate_bps is not None:
        if fee_rate_bps <= 0:
            return ZERO
        factor = Decimal(fee_rate_bps) / Decimal("10000")
    else:
        factor = CATEGORY_TAKER_FEE_FACTOR.get(category, Decimal("0.01"))
    if factor <= ZERO:
        return ZERO
    fee = factor * price * (ONE - price)
    return fee.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def round_settlement_temp(value: Decimal) -> int:
    """Round observed temperature to official whole-degree integer settlement value."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def c_to_f(celsius: Decimal) -> Decimal:
    """Convert Celsius to Fahrenheit with Decimal precision."""
    return (celsius * Decimal("9") / Decimal("5")) + Decimal("32")


def f_to_c(fahrenheit: Decimal) -> Decimal:
    """Convert Fahrenheit to Celsius with Decimal precision."""
    return (fahrenheit - Decimal("32")) * Decimal("5") / Decimal("9")


@dataclass(frozen=True)
class StationMetadata:
    """Authoritative airport weather station metadata for Polymarket resolution."""

    icao: str
    city: str
    station_name: str
    latitude: float
    longitude: float
    timezone: str
    unit: TemperatureUnit
    country: str
    is_us: bool
    aliases: tuple[str, ...] = ()
    bias_c: Decimal = ZERO


@dataclass(frozen=True)
class TemperatureBucket:
    """Parsed Polymarket daily-high temperature outcome bucket."""

    label: str
    unit: TemperatureUnit
    bound_type: BucketBoundType
    lower: Optional[int] = None  # Inclusive integer bound in unit
    upper: Optional[int] = None  # Inclusive integer bound in unit

    def contains_settled_int(self, temp_int: int) -> bool:
        """Return True if a whole-degree settled temperature resolves this bucket YES."""
        if self.bound_type == BucketBoundType.BELOW_OR_EQUAL:
            assert self.upper is not None
            return temp_int <= self.upper
        if self.bound_type == BucketBoundType.EXACT:
            assert self.lower is not None
            return temp_int == self.lower
        if self.bound_type == BucketBoundType.RANGE:
            assert self.lower is not None and self.upper is not None
            return self.lower <= temp_int <= self.upper
        if self.bound_type == BucketBoundType.ABOVE_OR_EQUAL:
            assert self.lower is not None
            return temp_int >= self.lower
        return False

    def continuous_bounds(self) -> tuple[Optional[float], Optional[float]]:
        """Continuous half-integer rounding bounds (low, high) matching integer rounding."""
        if self.bound_type == BucketBoundType.BELOW_OR_EQUAL:
            assert self.upper is not None
            return (None, float(self.upper) + 0.5)
        if self.bound_type == BucketBoundType.EXACT:
            assert self.lower is not None
            return (float(self.lower) - 0.5, float(self.lower) + 0.5)
        if self.bound_type == BucketBoundType.RANGE:
            assert self.lower is not None and self.upper is not None
            return (float(self.lower) - 0.5, float(self.upper) + 0.5)
        if self.bound_type == BucketBoundType.ABOVE_OR_EQUAL:
            assert self.lower is not None
            return (float(self.lower) - 0.5, None)
        return (None, None)


@dataclass(frozen=True)
class MarketOutcomeAsset:
    """Identifies an outcome token across Protocol V1 (token_id) and V2 (position_id)."""

    outcome: str  # "Yes" or "No"
    token_id: str
    position_id: Optional[str] = None
    protocol_version: ProtocolVersion = ProtocolVersion.V1
    last_price: Decimal = ZERO

    @property
    def primary_asset_id(self) -> str:
        """Return position_id for Protocol V2 markets, otherwise legacy token_id."""
        if self.protocol_version == ProtocolVersion.V2 and self.position_id:
            return self.position_id
        return self.token_id


@dataclass(frozen=True)
class PolymarketMarket:
    """Single binary sub-market inside a Polymarket event."""

    market_id: str
    condition_id: str
    event_id: str
    question: str
    group_item_title: str
    description: str
    category: MarketCategory
    end_date_utc: Optional[datetime]
    active: bool
    closed: bool
    neg_risk: bool
    protocol_version: ProtocolVersion
    collateral_symbol: str  # "pUSD" for V2, "USDC" for V1
    yes_asset: MarketOutcomeAsset
    no_asset: MarketOutcomeAsset
    tick_size: Decimal = Decimal("0.01")
    min_order_size: Decimal = Decimal("5")
    fee_rate_bps: Optional[int] = None
    winning_outcome: Optional[str] = None


@dataclass(frozen=True)
class PolymarketEvent:
    """Polymarket Event containing one or more binary markets."""

    event_id: str
    slug: str
    title: str
    description: str
    category: MarketCategory
    neg_risk: bool
    active: bool
    closed: bool
    end_date_utc: Optional[datetime]
    markets: tuple[PolymarketMarket, ...] = ()
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class WeatherBucketMarket:
    """Association between a Polymarket binary market and its parsed temperature bucket."""

    market: PolymarketMarket
    bucket: TemperatureBucket


@dataclass(frozen=True)
class WeatherEvent:
    """Verified daily temperature event bound unambiguously to an ICAO station."""

    event: PolymarketEvent
    station: StationMetadata
    target_date: date
    unit: TemperatureUnit
    buckets: tuple[WeatherBucketMarket, ...] = ()


@dataclass
class Order:
    """Order entity tracked across PAPER and LIVE lifecycles."""

    order_id: str
    external_id: str
    mode: ExecutionMode
    strategy: StrategyType
    protocol_version: ProtocolVersion
    event_id: str
    market_id: str
    asset_id: str
    station_icao: Optional[str]
    target_date: Optional[str]
    bucket_label: str
    trade_side: TradeSide
    order_type: OrderType
    limit_price: Decimal
    fair_prob_at_entry: Decimal
    shares: Decimal
    filled_shares: Decimal = ZERO
    avg_fill_price: Decimal = ZERO
    fee_usd: Decimal = ZERO
    queue_ahead_shares: Decimal = ZERO
    status: OrderStatus = OrderStatus.OPEN
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    notes: str = ""

    @property
    def notional_usd(self) -> Decimal:
        return (self.limit_price * self.shares).quantize(USD_QUANT, rounding=ROUND_HALF_UP)


@dataclass
class Position:
    """Open or settled position held in a Polymarket outcome asset."""

    position_id: str
    mode: ExecutionMode
    strategy: StrategyType
    event_id: str
    market_id: str
    asset_id: str
    station_icao: Optional[str]
    target_date: Optional[str]
    bucket_label: str
    trade_side: TradeSide
    shares: Decimal
    avg_entry_price: Decimal
    total_cost_usd: Decimal
    entry_fee_usd: Decimal = ZERO
    current_fair_prob: Decimal = ZERO
    current_mark_price: Decimal = ZERO
    status: PositionStatus = PositionStatus.OPEN
    settled_payout_usd: Decimal = ZERO
    realized_pnl_usd: Decimal = ZERO
    settlement_temp: Optional[Decimal] = None
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    settled_at: Optional[datetime] = None


@dataclass(frozen=True)
class BotState:
    """Persisted operational state snapshot."""

    mode: ExecutionMode
    equity_usd: Decimal
    starting_day_equity_usd: Decimal
    daily_realized_pnl_usd: Decimal
    geoblock_status: str
    geoblock_country: str
    paused_until_utc: Optional[datetime]
    manual_paused: bool
    ws_health: str
    last_scan_utc: Optional[datetime]
    last_error: str
