"""Data Transfer Objects (DTOs) for BOLT-PM (pure Python, zero I/O)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from src.domain.entities import (
    ONE,
    ZERO,
    PolymarketMarket,
    StationMetadata,
    TemperatureBucket,
)
from src.domain.enums import (
    ArbType,
    GeoblockState,
    MarketCategory,
    OracleActionSignal,
    OrderType,
    ProtocolVersion,
    StrategyType,
    TemperatureUnit,
    TradeSide,
)


@dataclass(frozen=True)
class GeoblockStatusDTO:
    """Result from GET https://polymarket.com/api/geoblock."""

    state: GeoblockState
    blocked: bool
    country: str = ""
    region: str = ""
    ip: str = ""
    checked_at: Optional[datetime] = None
    error: str = ""


@dataclass(frozen=True)
class OrderBookLevelDTO:
    """Single price/size level in a CLOB orderbook."""

    price: Decimal
    size: Decimal

    @property
    def notional_usd(self) -> Decimal:
        return self.price * self.size


@dataclass(frozen=True)
class OrderBookDTO:
    """Snapshot of a Polymarket CLOB orderbook for one outcome asset."""

    asset_id: str
    bids: tuple[OrderBookLevelDTO, ...] = ()  # Sorted descending by price
    asks: tuple[OrderBookLevelDTO, ...] = ()  # Sorted ascending by price
    tick_size: Decimal = Decimal("0.01")
    min_order_size: Decimal = Decimal("5")
    timestamp_utc: Optional[datetime] = None
    last_trade_price: Optional[Decimal] = None

    @property
    def best_bid(self) -> Optional[Decimal]:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> Optional[Decimal]:
        return self.asks[0].price if self.asks else None

    @property
    def best_bid_size(self) -> Decimal:
        return self.bids[0].size if self.bids else ZERO

    @property
    def best_ask_size(self) -> Decimal:
        return self.asks[0].size if self.asks else ZERO

    @property
    def midpoint(self) -> Optional[Decimal]:
        if self.best_bid is not None and self.best_ask is not None:
            return (self.best_bid + self.best_ask) / Decimal("2")
        return self.best_ask or self.best_bid

    @property
    def spread(self) -> Optional[Decimal]:
        if self.best_bid is not None and self.best_ask is not None:
            return self.best_ask - self.best_bid
        return None

    def ask_depth_usd_at_or_below(self, max_price: Decimal) -> Decimal:
        return sum(
            (lvl.price * lvl.size for lvl in self.asks if lvl.price <= max_price),
            ZERO,
        )

    def bid_depth_usd_at_or_above(self, min_price: Decimal) -> Decimal:
        return sum(
            (lvl.price * lvl.size for lvl in self.bids if lvl.price >= min_price),
            ZERO,
        )


@dataclass(frozen=True)
class PriceHistoryPointDTO:
    """Single historical price bar from CLOB /prices-history."""

    timestamp_utc: datetime
    price: Decimal


@dataclass(frozen=True)
class MetarObservationDTO:
    """Single parsed METAR report from aviationweather.gov."""

    icao: str
    obs_time_utc: datetime
    local_date: date
    raw_ob: str
    is_speci: bool
    temp_c: Decimal
    temp_unit: Decimal
    unit: TemperatureUnit
    has_t_group_precision: bool


@dataclass(frozen=True)
class MetarDailySummaryDTO:
    """Aggregated local-day METAR summary for an ICAO station and target calendar date."""

    icao: str
    target_date: date
    unit: TemperatureUnit
    observed_max_c: Optional[Decimal]
    observed_max_unit: Optional[Decimal]
    latest_temp_unit: Optional[Decimal]
    latest_obs_utc: Optional[datetime]
    observation_count: int
    has_t_group_precision: bool
    observations: tuple[MetarObservationDTO, ...] = ()


@dataclass(frozen=True)
class ModelTrajectorySetDTO:
    """Hourly temperature trajectories (Celsius) for one NWP/AI model."""

    model_name: str  # "ecmwf_ifs025", "ecmwf_aifs025", "gfs025", "hrrr"
    timestamps_utc: tuple[datetime, ...]
    # Shape: list of members, each member has len(timestamps_utc) Optional[float] temps in C
    member_temps_c: tuple[tuple[Optional[float], ...], ...]


@dataclass(frozen=True)
class EnsembleForecastBundleDTO:
    """Combined 133-member multi-model ensemble + optional US HRRR forecast for one station."""

    icao: str
    fetched_at_utc: datetime
    models: dict[str, ModelTrajectorySetDTO] = field(default_factory=dict)

    @property
    def total_ensemble_members(self) -> int:
        return sum(
            len(m.member_temps_c)
            for name, m in self.models.items()
            if name != "hrrr"
        )


@dataclass(frozen=True)
class BucketValuationDTO:
    """Oracle probability and market edge valuation for a single temperature bucket."""

    market: PolymarketMarket
    bucket: TemperatureBucket
    fair_prob_yes: Decimal
    fair_prob_no: Decimal
    market_best_bid_yes: Optional[Decimal]
    market_best_ask_yes: Optional[Decimal]
    market_best_ask_no: Optional[Decimal]
    market_mid_yes: Decimal
    maker_edge_yes: Decimal
    taker_edge_yes: Decimal
    taker_edge_no: Decimal
    is_dead_bucket: bool
    is_metar_lock_in: bool
    per_model_probs: dict[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class WeatherOracleResultDTO:
    """Full mathematical valuation for one daily city temperature event."""

    event_id: str
    station: StationMetadata
    target_date: date
    local_time_iso: str
    unit: TemperatureUnit
    metar_summary: Optional[MetarDailySummaryDTO]
    ensemble_mean_unit: Decimal
    ensemble_std_unit: Decimal
    ensemble_member_count: int
    hrrr_used: bool
    model_weights: dict[str, Decimal]
    bucket_valuations: tuple[BucketValuationDTO, ...]
    best_bucket_label: str
    best_market_price: Decimal
    best_fair_prob: Decimal
    best_net_edge: Decimal
    action_signal: OracleActionSignal
    computed_at_utc: datetime


@dataclass(frozen=True)
class ArbLegDTO:
    """One atomic execution leg of a structural arbitrage bundle."""

    market_id: str
    question: str
    asset_id: str
    protocol_version: ProtocolVersion
    trade_side: TradeSide
    best_ask: Decimal
    available_shares: Decimal
    taker_fee_per_share: Decimal


@dataclass(frozen=True)
class ArbOpportunityDTO:
    """Detected risk-free mathematical arbitrage opportunity."""

    arb_id: str
    arb_type: ArbType
    event_id: str
    title: str
    category: MarketCategory
    legs: tuple[ArbLegDTO, ...]
    sum_ask_cost: Decimal
    total_fees_per_set: Decimal
    net_edge: Decimal
    max_executable_sets: Decimal
    max_notional_usd: Decimal
    detected_at_utc: datetime


@dataclass(frozen=True)
class TradeProposalDTO:
    """Candidate trade submitted to the Risk & Kelly Sizing Engine."""

    strategy: StrategyType
    category: MarketCategory
    event_id: str
    market_id: str
    asset_id: str
    protocol_version: ProtocolVersion
    station_icao: Optional[str]
    target_date: Optional[str]
    bucket_label: str
    trade_side: TradeSide
    order_type: OrderType
    fair_prob: Decimal
    exec_price: Decimal
    fee_per_share: Decimal
    net_edge: Decimal
    visible_depth_usd: Decimal
    tick_size: Decimal = Decimal("0.01")
    is_dead_bucket: bool = False
    is_metar_lock_in: bool = False
    is_arb_leg: bool = False
    notes: str = ""


@dataclass(frozen=True)
class SizedTradeDTO:
    """Approved trade with exact Fractional Kelly sizing and guardrail audit."""

    proposal: TradeProposalDTO
    approved: bool
    reject_reason: str = ""
    raw_kelly_fraction: Decimal = ZERO
    scaled_kelly_fraction: Decimal = ZERO
    stake_usd: Decimal = ZERO
    shares: Decimal = ZERO


@dataclass(frozen=True)
class SimulatedFillDTO:
    """Outcome of Paper CLOB simulation for maker or taker execution."""

    filled: bool
    filled_shares: Decimal = ZERO
    avg_fill_price: Decimal = ZERO
    fee_usd: Decimal = ZERO
    reason: str = ""


@dataclass(frozen=True)
class BrierScoreRecordDTO:
    """Historical forecast scoring row for dynamic model weighting."""

    station_icao: str
    target_date: str
    model_name: str
    brier_score: Decimal
    settled_bucket: str
    settled_temp: Decimal
    scored_at_utc: datetime
