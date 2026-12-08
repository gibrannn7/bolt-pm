"""Integration test: SQLite WAL lifecycle -> Paper Fill -> Post-Midnight METAR Settlement -> Brier Scoring."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import pytest

from src.domain.dtos import (
    EnsembleForecastBundleDTO,
    MetarDailySummaryDTO,
    ModelTrajectorySetDTO,
    OrderBookDTO,
    OrderBookLevelDTO,
)
from src.domain.entities import PolymarketEvent
from src.domain.enums import (
    ExecutionMode,
    OrderStatus,
    PositionStatus,
    TemperatureUnit,
)
from src.domain.interfaces import IGammaClient, IMetarClient
from src.infrastructure.persistence.repositories import SqliteStateRepository
from src.infrastructure.weather.station_registry import (
    build_weather_event,
    get_station_by_icao,
    parse_temperature_bucket,
)
from src.use_cases.execution_engine import ExecutionEngine
from src.use_cases.risk_engine import RiskKellyEngine
from src.use_cases.settlement_engine import SettlementEngine
from src.use_cases.weather_oracle import WeatherOracleEngine


class _FakeMetarSettlement(IMetarClient):
    def __init__(self, final_max_f: Decimal) -> None:
        self._final_max_f = final_max_f

    async def fetch_daily_summaries(self, stations, target_dates_by_icao, hours=24):
        out = {}
        for st in stations:
            out[st.icao] = MetarDailySummaryDTO(
                icao=st.icao,
                target_date=target_dates_by_icao[st.icao],
                unit=st.unit,
                observed_max_c=Decimal("12.0"),
                observed_max_unit=self._final_max_f,
                latest_temp_unit=self._final_max_f,
                latest_obs_utc=datetime(2026, 12, 8, 21, 51, tzinfo=timezone.utc),
                observation_count=24,
                has_t_group_precision=True,
            )
        return out


class _FakeGamma(IGammaClient):
    async def fetch_active_weather_events(self):
        return []

    async def fetch_active_arb_events(self):
        return []

    async def fetch_resolved_weather_events(self, days=14):
        return []

    async def fetch_event_by_id(self, event_id: str):
        return None


class _FakeClob:
    async def get_orderbook(self, asset_id: str):
        return None

    async def get_midpoint(self, asset_id: str):
        return None

    async def get_prices_history(self, asset_id: str, start_ts: int, end_ts: int, fidelity: int = 60):
        return []

    async def get_fee_rate_bps(self, asset_id: str):
        return None

    async def post_live_order(self, **kwargs):
        return {}

    async def cancel_live_order(self, external_order_id: str):
        return True


@pytest.mark.asyncio
async def test_full_paper_maker_fill_settlement_and_brier_pipeline(
    tmp_path, sample_klga_event: PolymarketEvent
) -> None:
    db_path = str(tmp_path / "bolt_pm_int.db")
    repo = SqliteStateRepository(db_path)
    await repo.init_schema()
    state = await repo.get_or_create_bot_state("PAPER", Decimal("1000.00"))

    we = build_weather_event(sample_klga_event)
    assert we is not None

    # Ensemble tightly centered at 53.6 F (12.0 C) -> bucket "53-54°F" has high fair prob (>0.65)
    t_utc = tuple(datetime(2026, 12, 8, h, 0, tzinfo=timezone.utc) for h in range(12, 23))
    ifs = ModelTrajectorySetDTO("ecmwf_ifs025", t_utc, tuple(tuple(12.0 for _ in t_utc) for _ in range(51)))
    aifs = ModelTrajectorySetDTO("ecmwf_aifs025", t_utc, tuple(tuple(12.0 for _ in t_utc) for _ in range(51)))
    gfs = ModelTrajectorySetDTO("gfs025", t_utc, tuple(tuple(11.9 for _ in t_utc) for _ in range(31)))
    bundle = EnsembleForecastBundleDTO(
        icao="KLGA",
        fetched_at_utc=t_utc[0],
        models={"ecmwf_ifs025": ifs, "ecmwf_aifs025": aifs, "gfs025": gfs},
    )

    # Market severely underprices "53-54°F" (bid 0.30 / ask 0.34)
    books: dict[str, OrderBookDTO] = {}
    target_asset = ""
    for bm in we.buckets:
        aid = bm.market.yes_asset.primary_asset_id
        if bm.bucket.label == "53-54°F":
            target_asset = aid
            books[aid] = OrderBookDTO(
                asset_id=aid,
                bids=(OrderBookLevelDTO(Decimal("0.30"), Decimal("200")),),
                asks=(OrderBookLevelDTO(Decimal("0.34"), Decimal("200")),),
                tick_size=Decimal("0.01"),
            )
        else:
            books[aid] = OrderBookDTO(
                asset_id=aid,
                bids=(OrderBookLevelDTO(Decimal("0.15"), Decimal("200")),),
                asks=(OrderBookLevelDTO(Decimal("0.18"), Decimal("200")),),
                tick_size=Decimal("0.01"),
            )

    oracle = WeatherOracleEngine()
    scan_t = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
    oracle_res = oracle.evaluate_event(
        weather_event=we,
        metar_summary=None,
        ensemble_bundle=bundle,
        orderbooks_by_asset=books,
        now_utc=scan_t,
    )
    await repo.upsert_weather_snapshot(oracle_res)
    await repo.save_forecast_snapshot(oracle_res)

    exec_eng = ExecutionEngine(
        mode=ExecutionMode.PAPER,
        clob_client=_FakeClob(),  # type: ignore[arg-type]
        repository=repo,
    )
    risk = RiskKellyEngine()
    proposals = exec_eng.build_weather_proposals(oracle_res, books)
    sized = risk.size_proposals(
        proposals=proposals,
        bot_state=state,
        open_positions=[],
        open_orders=[],
        now_utc=scan_t,
    )
    placed_orders, _ = await exec_eng.execute_sized_trades(
        sized_trades=sized,
        orderbooks=books,
        now_utc=scan_t,
    )
    assert len(placed_orders) >= 1
    maker_order = next(o for o in placed_orders if o.asset_id == target_asset)
    assert maker_order.status == OrderStatus.OPEN
    assert maker_order.limit_price == Decimal("0.3100")

    # Next tick 5 minutes later: live book ask crosses down to 0.31 -> maker order fills with $0 fee!
    books_crossed = {
        target_asset: OrderBookDTO(
            asset_id=target_asset,
            bids=(OrderBookLevelDTO(Decimal("0.30"), Decimal("100")),),
            asks=(OrderBookLevelDTO(Decimal("0.31"), Decimal("150")),),
        )
    }
    filled_positions = await exec_eng.maintain_open_orders(
        open_orders=[maker_order],
        orderbooks=books_crossed,
        latest_fair_probs_by_market={maker_order.market_id: maker_order.fair_prob_at_entry},
        now_utc=datetime(2026, 12, 8, 15, 5, tzinfo=timezone.utc),
    )
    assert len(filled_positions) == 1
    assert filled_positions[0].entry_fee_usd == Decimal("0")

    # Settlement attempt BEFORE midnight + 90m buffer -> MUST defer
    settlement = SettlementEngine(
        metar_client=_FakeMetarSettlement(final_max_f=Decimal("53.60")),
        gamma_client=_FakeGamma(),
        repository=repo,
        station_lookup=get_station_by_icao,
        bucket_parser=parse_temperature_bucket,
        post_midnight_buffer_min=90,
    )
    # 2026-12-09 05:30Z = 00:30 EST (< 01:30 EST buffer)
    _, early_settled = await settlement.settle_due_positions(
        state, now_utc=datetime(2026, 12, 9, 5, 30, tzinfo=timezone.utc)
    )
    assert len(early_settled) == 0

    # 2026-12-09 07:00Z = 02:00 EST (>= 01:30 EST buffer) -> SETTLES WIN + SCORES BRIER!
    new_state, settled = await settlement.settle_due_positions(
        state, now_utc=datetime(2026, 12, 9, 7, 0, tzinfo=timezone.utc)
    )
    assert len(settled) == 1
    assert settled[0].status == PositionStatus.SETTLED_WIN
    assert settled[0].realized_pnl_usd > Decimal("0")
    assert new_state.equity_usd > Decimal("1000.00")

    # Verify per-model Brier scores persisted
    brier_avgs = await repo.get_model_brier_averages(station_icao="KLGA")
    assert "ecmwf_ifs025" in brier_avgs
    assert "ecmwf_aifs025" in brier_avgs
    assert "gfs025" in brier_avgs
    assert "ensemble_oracle" in brier_avgs
    assert "market_baseline" in brier_avgs
    assert brier_avgs["ensemble_oracle"] < brier_avgs["market_baseline"]
