"""Pure domain interfaces (ABCs / Protocols) enforcing Dependency Inversion."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional, Sequence

from src.domain.dtos import (
    ArbOpportunityDTO,
    BrierScoreRecordDTO,
    EnsembleForecastBundleDTO,
    GeoblockStatusDTO,
    MetarDailySummaryDTO,
    OrderBookDTO,
    PriceHistoryPointDTO,
    WeatherOracleResultDTO,
)
from src.domain.entities import (
    BotState,
    Order,
    PolymarketEvent,
    Position,
    StationMetadata,
)
from src.domain.enums import OrderType, ProtocolVersion


class IGeoblockClient(ABC):
    @abstractmethod
    async def check(self) -> GeoblockStatusDTO:
        """Query https://polymarket.com/api/geoblock and return parsed status."""


class IGammaClient(ABC):
    @abstractmethod
    async def fetch_active_weather_events(self) -> list[PolymarketEvent]:
        """Discover active daily temperature multi-bucket events."""

    @abstractmethod
    async def fetch_active_arb_events(self) -> list[PolymarketEvent]:
        """Discover active NegRisk and date-series events for structural arb scanning."""

    @abstractmethod
    async def fetch_resolved_weather_events(
        self, days: int = 14
    ) -> list[PolymarketEvent]:
        """Fetch recently resolved temperature events for backtesting and settlement cross-check."""

    @abstractmethod
    async def fetch_event_by_id(self, event_id: str) -> Optional[PolymarketEvent]:
        """Fetch latest event state by ID for resolution verification."""


class IClobClient(ABC):
    @abstractmethod
    async def get_orderbook(self, asset_id: str) -> Optional[OrderBookDTO]:
        """Fetch public live orderbook snapshot for an outcome token/position."""

    @abstractmethod
    async def get_midpoint(self, asset_id: str) -> Optional[Decimal]:
        """Fetch public CLOB midpoint price."""

    @abstractmethod
    async def get_prices_history(
        self,
        asset_id: str,
        start_ts: int,
        end_ts: int,
        fidelity: int = 60,
    ) -> list[PriceHistoryPointDTO]:
        """Fetch bounded historical price bars using explicit startTs and endTs."""

    @abstractmethod
    async def get_fee_rate_bps(self, asset_id: str) -> Optional[int]:
        """Fetch fee rate in bps if advertised by CLOB."""

    @abstractmethod
    async def post_live_order(
        self,
        *,
        asset_id: str,
        protocol_version: ProtocolVersion,
        price: Decimal,
        shares: Decimal,
        order_type: OrderType,
        tick_size: Decimal,
    ) -> dict[str, Any]:
        """Post a live order via polymarket-client (V2 position_id or V1 token_id)."""

    @abstractmethod
    async def cancel_live_order(self, external_order_id: str) -> bool:
        """Cancel a resting live order on the CLOB."""


class IMetarClient(ABC):
    @abstractmethod
    async def fetch_daily_summaries(
        self,
        stations: Sequence[StationMetadata],
        target_dates_by_icao: dict[str, date],
        hours: int = 24,
    ) -> dict[str, MetarDailySummaryDTO]:
        """Fetch batched live METAR observations filtered strictly to local calendar day."""


class IEnsembleClient(ABC):
    @abstractmethod
    async def fetch_ensembles(
        self,
        stations: Sequence[StationMetadata],
        include_hrrr_for_us: bool = True,
        forecast_days: int = 3,
    ) -> dict[str, EnsembleForecastBundleDTO]:
        """Fetch batched 133-member ensemble (+ US HRRR) trajectories for active stations."""


class IStateRepository(ABC):
    @abstractmethod
    async def init_schema(self) -> None:
        """Ensure SQLite WAL tables and indexes exist."""

    @abstractmethod
    async def get_or_create_bot_state(self, default_mode: str, initial_equity: Decimal) -> BotState:
        """Load singleton bot state, initializing on first boot."""

    @abstractmethod
    async def update_bot_state(self, state: BotState) -> None:
        """Persist updated bot operational state."""

    @abstractmethod
    async def record_equity_point(
        self, equity_usd: Decimal, open_exposure_usd: Decimal, realized_pnl_usd: Decimal, ts: datetime
    ) -> None:
        """Append point to equity ledger."""

    @abstractmethod
    async def upsert_weather_snapshot(self, result: WeatherOracleResultDTO) -> None:
        """Store latest weather oracle snapshot for dashboard matrix."""

    @abstractmethod
    async def save_forecast_snapshot(self, result: WeatherOracleResultDTO) -> None:
        """Persist per-model probability vectors prior to settlement for Brier scoring."""

    @abstractmethod
    async def get_forecast_snapshot(
        self, station_icao: str, target_date: str
    ) -> Optional[dict[str, dict[str, Decimal]]]:
        """Load stored per-model bucket probabilities for settlement Brier scoring."""

    @abstractmethod
    async def save_arb_opportunities(self, opportunities: Sequence[ArbOpportunityDTO]) -> None:
        """Store recently detected structural arbitrage opportunities."""

    @abstractmethod
    async def save_order(self, order: Order) -> None:
        """Insert or update an order record."""

    @abstractmethod
    async def get_open_orders(self) -> list[Order]:
        """Return all OPEN / PARTIAL resting orders."""

    @abstractmethod
    async def save_position(self, position: Position) -> None:
        """Insert or update a position record."""

    @abstractmethod
    async def get_open_positions(self) -> list[Position]:
        """Return all OPEN positions."""

    @abstractmethod
    async def get_all_positions(self, limit: int = 200) -> list[Position]:
        """Return recent open and settled positions."""

    @abstractmethod
    async def save_brier_scores(self, records: Sequence[BrierScoreRecordDTO]) -> None:
        """Persist settlement Brier score records."""

    @abstractmethod
    async def get_model_brier_averages(
        self, station_icao: Optional[str] = None
    ) -> dict[str, Decimal]:
        """Return mean Brier score per model (station-specific or global)."""


class INotifier(ABC):
    @abstractmethod
    async def send_alert(self, text: str) -> bool:
        """Send a plain-text (zero-emoji) operational alert."""
