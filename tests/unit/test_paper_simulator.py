"""Unit tests for Realistic CLOB Paper Simulator & Maker-First Execution Lifecycle."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import pytest

from src.domain.dtos import OrderBookDTO, OrderBookLevelDTO
from src.domain.entities import ZERO, Order, compute_taker_fee_per_share
from src.domain.enums import (
    ExecutionMode,
    MarketCategory,
    OrderStatus,
    OrderType,
    ProtocolVersion,
    StrategyType,
    TradeSide,
)
from src.infrastructure.persistence.repositories import SqliteStateRepository
from src.use_cases.execution_engine import ExecutionEngine
from src.use_cases.paper_simulator import PaperOrderbookSimulator


class _DummyClob:
    async def get_orderbook(self, asset_id: str):  # pragma: no cover
        return None

    async def get_midpoint(self, asset_id: str):  # pragma: no cover
        return None

    async def get_prices_history(self, asset_id: str, start_ts: int, end_ts: int, fidelity: int = 60):  # pragma: no cover
        return []

    async def get_fee_rate_bps(self, asset_id: str):  # pragma: no cover
        return None

    async def post_live_order(self, **kwargs):  # pragma: no cover
        return {}

    async def cancel_live_order(self, external_order_id: str):  # pragma: no cover
        return True


def test_exact_polymarket_category_taker_fees() -> None:
    # Weather: $0.25 / 100 shares at p=0.50 -> $0.0025 per share
    fee_weather_50 = compute_taker_fee_per_share(Decimal("0.50"), MarketCategory.WEATHER)
    assert fee_weather_50 == Decimal("0.002500")
    assert fee_weather_50 * Decimal("100") == Decimal("0.250000")

    # Scaled by p * (1 - p): at p=0.20, 0.01 * 0.20 * 0.80 = 0.0016
    fee_weather_20 = compute_taker_fee_per_share(Decimal("0.20"), MarketCategory.WEATHER)
    assert fee_weather_20 == Decimal("0.001600")

    # Geopolitics: strictly 0%
    assert compute_taker_fee_per_share(Decimal("0.50"), MarketCategory.GEOPOLITICS) == ZERO


def test_passive_maker_quote_and_queue_fill_simulation() -> None:
    sim = PaperOrderbookSimulator()
    book_initial = OrderBookDTO(
        asset_id="a1",
        bids=(OrderBookLevelDTO(Decimal("0.38"), Decimal("100")),),
        asks=(OrderBookLevelDTO(Decimal("0.42"), Decimal("100")),),
        tick_size=Decimal("0.01"),
    )
    quote = sim.select_passive_maker_price(
        book=book_initial,
        fair_prob=Decimal("0.55"),
        min_maker_edge=Decimal("0.08"),
    )
    assert quote is not None
    limit_px, _ = quote
    # Spread is 0.04 > 0.01 -> steps 1 tick inside spread to 0.39 (strictly < 0.42 ask)
    assert limit_px == Decimal("0.3900")

    resting_order = Order(
        order_id="ORD-1",
        external_id="PAPER-ORD-1",
        mode=ExecutionMode.PAPER,
        strategy=StrategyType.WEATHER_MAKER,
        protocol_version=ProtocolVersion.V2,
        event_id="ev1",
        market_id="mk1",
        asset_id="a1",
        station_icao="KLGA",
        target_date="2026-12-08",
        bucket_label="53-54°F",
        trade_side=TradeSide.BUY_YES,
        order_type=OrderType.GTC,
        limit_price=limit_px,
        fair_prob_at_entry=Decimal("0.55"),
        shares=Decimal("50"),
    )

    # Next tick: ask still 0.40 > 0.39 -> MUST NOT fill
    book_no_cross = OrderBookDTO(
        asset_id="a1",
        bids=(OrderBookLevelDTO(Decimal("0.39"), Decimal("100")),),
        asks=(OrderBookLevelDTO(Decimal("0.40"), Decimal("100")),),
    )
    res_wait = sim.check_resting_maker_fill(resting_order, book_no_cross)
    assert res_wait.filled is False

    # Subsequent tick: ask drops to 0.39 <= limit 0.39 -> FILLS with $0.00 maker fee!
    book_crossed = OrderBookDTO(
        asset_id="a1",
        bids=(OrderBookLevelDTO(Decimal("0.38"), Decimal("100")),),
        asks=(OrderBookLevelDTO(Decimal("0.39"), Decimal("80")),),
    )
    res_fill = sim.check_resting_maker_fill(resting_order, book_crossed)
    assert res_fill.filled is True
    assert res_fill.filled_shares == Decimal("50.00")
    assert res_fill.avg_fill_price == Decimal("0.3900")
    assert res_fill.fee_usd == ZERO


def test_taker_ask_walk_vwap_and_fee_simulation() -> None:
    sim = PaperOrderbookSimulator()
    book = OrderBookDTO(
        asset_id="a-taker",
        asks=(
            OrderBookLevelDTO(Decimal("0.50"), Decimal("60")),
            OrderBookLevelDTO(Decimal("0.52"), Decimal("80")),
        ),
    )
    fill = sim.simulate_taker_fill(
        book=book,
        target_shares=Decimal("100"),
        max_price=Decimal("0.52"),
        category=MarketCategory.WEATHER,
    )
    assert fill.filled is True
    assert fill.filled_shares == Decimal("100.00")
    # VWAP = (60*0.50 + 40*0.52) / 100 = 50.80 / 100 = 0.5080
    assert fill.avg_fill_price == Decimal("0.5080")
    # Fee = 60 * 0.0025 + 40 * (0.01 * 0.52 * 0.48) = 0.15 + 0.09984 = $0.25
    assert fill.fee_usd == Decimal("0.25")


@pytest.mark.asyncio
async def test_maker_requote_on_fair_shift_and_age_expiry(tmp_path) -> None:
    repo = SqliteStateRepository(str(tmp_path / "exec_test.db"))
    await repo.init_schema()
    engine = ExecutionEngine(
        mode=ExecutionMode.PAPER,
        clob_client=_DummyClob(),  # type: ignore[arg-type]
        repository=repo,
        max_maker_order_age_min=20,
        maker_requote_fair_shift=Decimal("0.03"),
    )

    t0 = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    ord_shift = Order(
        order_id="ORD-SHIFT",
        external_id="PAPER-SHIFT",
        mode=ExecutionMode.PAPER,
        strategy=StrategyType.WEATHER_MAKER,
        protocol_version=ProtocolVersion.V2,
        event_id="ev1",
        market_id="mk-shift",
        asset_id="a-shift",
        station_icao="KLGA",
        target_date="2026-12-08",
        bucket_label="53-54°F",
        trade_side=TradeSide.BUY_YES,
        order_type=OrderType.GTC,
        limit_price=Decimal("0.35"),
        fair_prob_at_entry=Decimal("0.50"),
        shares=Decimal("40"),
        created_at=t0,
        updated_at=t0,
    )
    ord_aged = Order(
        order_id="ORD-AGE",
        external_id="PAPER-AGE",
        mode=ExecutionMode.PAPER,
        strategy=StrategyType.WEATHER_MAKER,
        protocol_version=ProtocolVersion.V2,
        event_id="ev1",
        market_id="mk-age",
        asset_id="a-age",
        station_icao="KLGA",
        target_date="2026-12-08",
        bucket_label="55-56°F",
        trade_side=TradeSide.BUY_YES,
        order_type=OrderType.GTC,
        limit_price=Decimal("0.25"),
        fair_prob_at_entry=Decimal("0.40"),
        shares=Decimal("40"),
        created_at=t0 - timedelta(minutes=25),
        updated_at=t0 - timedelta(minutes=25),
    )
    await repo.save_order(ord_shift)
    await repo.save_order(ord_aged)

    await engine.maintain_open_orders(
        open_orders=[ord_shift, ord_aged],
        orderbooks={},
        latest_fair_probs_by_market={
            "mk-shift": Decimal("0.54"),  # shifted by +0.04 >= 0.03 -> CANCELLED
            "mk-age": Decimal("0.40"),    # aged 25m > 20m -> EXPIRED
        },
        now_utc=t0 + timedelta(minutes=2),
    )

    remaining_open = await repo.get_open_orders()
    assert len(remaining_open) == 0
    assert ord_shift.status == OrderStatus.CANCELLED
    assert ord_aged.status == OrderStatus.EXPIRED
