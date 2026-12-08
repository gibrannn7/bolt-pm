"""Main Async Bot Orchestrator coordinating all BOLT-PM engines."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal
import logging
from typing import Callable, Optional

from src.config.settings import Settings
from src.domain.dtos import (
    EnsembleForecastBundleDTO,
    MetarDailySummaryDTO,
    OrderBookDTO,
    WeatherOracleResultDTO,
)
from src.domain.entities import (
    ZERO,
    BotState,
    PolymarketEvent,
    StationMetadata,
    WeatherEvent,
)
from src.domain.enums import ExecutionMode, GeoblockState
from src.domain.interfaces import (
    IClobClient,
    IEnsembleClient,
    IGammaClient,
    IGeoblockClient,
    IMetarClient,
    INotifier,
    IStateRepository,
)
from src.use_cases.execution_engine import ExecutionEngine
from src.use_cases.risk_engine import RiskKellyEngine
from src.use_cases.settlement_engine import SettlementEngine
from src.use_cases.structural_arb import StructuralArbitrageScanner
from src.use_cases.weather_oracle import WeatherOracleEngine

logger = logging.getLogger(__name__)


class BoltPmOrchestrator:
    """End-to-end quantitative Polymarket trading and arbitrage orchestrator."""

    def __init__(
        self,
        *,
        settings: Settings,
        geoblock_client: IGeoblockClient,
        gamma_client: IGammaClient,
        clob_client: IClobClient,
        metar_client: IMetarClient,
        ensemble_client: IEnsembleClient,
        repository: IStateRepository,
        weather_event_builder: Callable[[PolymarketEvent], Optional[WeatherEvent]],
        station_lookup: Callable[[str], Optional[StationMetadata]],
        bucket_parser: Callable[[str, object], Optional[object]],
        notifier: Optional[INotifier] = None,
    ) -> None:
        self._settings = settings
        self._geoblock = geoblock_client
        self._gamma = gamma_client
        self._clob = clob_client
        self._metar = metar_client
        self._ensemble = ensemble_client
        self._repo = repository
        self._build_weather_event = weather_event_builder
        self._notifier = notifier

        self._weather_oracle = WeatherOracleEngine(
            min_maker_edge=settings.min_maker_edge,
            min_taker_edge=settings.min_taker_edge,
            min_model_prob=settings.min_model_prob,
            dead_bucket_min_no_prob=settings.dead_bucket_min_no_prob,
            dead_bucket_max_no_ask=settings.dead_bucket_max_no_ask,
        )
        self._arb_scanner = StructuralArbitrageScanner(
            min_edge_buffer=settings.min_arb_edge_buffer,
            min_notional_usd=settings.min_book_depth_usd,
        )
        self._risk_engine = RiskKellyEngine(
            kelly_fraction=settings.kelly_fraction,
            min_maker_edge=settings.min_maker_edge,
            min_taker_edge=settings.min_taker_edge,
            min_model_prob=settings.min_model_prob,
            dead_bucket_min_no_prob=settings.dead_bucket_min_no_prob,
            dead_bucket_max_no_ask=settings.dead_bucket_max_no_ask,
            min_arb_edge_buffer=settings.min_arb_edge_buffer,
            max_single_bucket_pct=settings.max_single_bucket_pct,
            max_event_cluster_pct=settings.max_event_cluster_pct,
            max_portfolio_exposure_pct=settings.max_portfolio_exposure_pct,
            min_book_depth_usd=settings.min_book_depth_usd,
            daily_drawdown_limit_pct=settings.daily_drawdown_limit_pct,
            drawdown_pause_hours=settings.drawdown_pause_hours,
        )
        self._execution = ExecutionEngine(
            mode=ExecutionMode(settings.execution_mode),
            clob_client=clob_client,
            repository=repository,
            notifier=notifier,
            min_maker_edge=settings.min_maker_edge,
            min_taker_edge=settings.min_taker_edge,
            max_maker_order_age_min=settings.max_maker_order_age_min,
            maker_requote_fair_shift=settings.maker_requote_fair_shift,
        )
        self._settlement = SettlementEngine(
            metar_client=metar_client,
            gamma_client=gamma_client,
            repository=repository,
            station_lookup=station_lookup,
            bucket_parser=bucket_parser,  # type: ignore[arg-type]
            notifier=notifier,
            post_midnight_buffer_min=settings.settlement_post_midnight_buffer_min,
        )

        # In-memory TTL caches to stay well within free API rate limits and low RAM
        self._last_ensemble_fetch: Optional[datetime] = None
        self._ensemble_cache: dict[str, EnsembleForecastBundleDTO] = {}
        self._last_metar_fetch: Optional[datetime] = None
        self._metar_cache: dict[str, MetarDailySummaryDTO] = {}
        self._last_settlement_run: Optional[datetime] = None
        self._latest_oracle_results: list[WeatherOracleResultDTO] = []

    async def startup(self) -> BotState:
        """Initialize SQLite schema and run mandatory startup geoblock verification."""
        await self._repo.init_schema()
        state = await self._repo.get_or_create_bot_state(
            default_mode=self._settings.execution_mode,
            initial_equity=self._settings.initial_paper_equity_usd,
        )
        geo = await self._geoblock.check()
        mode = ExecutionMode(self._settings.execution_mode)

        if mode == ExecutionMode.LIVE and (geo.blocked or geo.state != GeoblockState.CLEAR):
            err_msg = (
                f"Startup geoblock gate failed in LIVE mode: "
                f"state={geo.state.value} country={geo.country} error={geo.error}"
            )
            state = BotState(
                mode=mode,
                equity_usd=state.equity_usd,
                starting_day_equity_usd=state.starting_day_equity_usd,
                daily_realized_pnl_usd=state.daily_realized_pnl_usd,
                geoblock_status=geo.state.value,
                geoblock_country=geo.country,
                paused_until_utc=state.paused_until_utc,
                manual_paused=state.manual_paused,
                ws_health="GEOBLOCK_HALTED",
                last_scan_utc=datetime.now(timezone.utc),
                last_error=err_msg,
            )
            await self._repo.update_bot_state(state)
            raise RuntimeError(err_msg)

        state = BotState(
            mode=mode,
            equity_usd=state.equity_usd,
            starting_day_equity_usd=state.starting_day_equity_usd,
            daily_realized_pnl_usd=state.daily_realized_pnl_usd,
            geoblock_status=geo.state.value,
            geoblock_country=geo.country,
            paused_until_utc=state.paused_until_utc,
            manual_paused=state.manual_paused,
            ws_health="POLLING_OK",
            last_scan_utc=datetime.now(timezone.utc),
            last_error="",
        )
        await self._repo.update_bot_state(state)
        logger.info(
            "BOLT-PM v1.0 started | mode=%s | equity=$%.2f | geoblock=%s (%s)",
            mode.value,
            state.equity_usd,
            geo.state.value,
            geo.country or "N/A",
        )
        return state

    async def run_cycle(self, now_utc: Optional[datetime] = None) -> dict[str, int]:
        """Run one complete scan -> oracle -> arb -> risk -> execution -> settlement cycle."""
        now = now_utc or datetime.now(timezone.utc)
        state = await self._repo.get_or_create_bot_state(
            default_mode=self._settings.execution_mode,
            initial_equity=self._settings.initial_paper_equity_usd,
        )

        # 1. Run automatic settlement check if interval elapsed
        if (
            self._last_settlement_run is None
            or (now - self._last_settlement_run).total_seconds() >= self._settings.settlement_poll_interval_sec
        ):
            state, _ = await self._settlement.settle_due_positions(state, now_utc=now)
            self._last_settlement_run = now

        # 2. Discover active weather & arb markets from Gamma
        raw_weather_events = await self._gamma.fetch_active_weather_events()
        weather_events: list[WeatherEvent] = []
        for ev in raw_weather_events:
            parsed = self._build_weather_event(ev)
            if parsed is not None:
                weather_events.append(parsed)

        arb_events = await self._gamma.fetch_active_arb_events()

        # 3. Poll METAR & 133-member Ensemble + US HRRR on their cadences
        stations = list({we.station.icao: we.station for we in weather_events}.values())
        dates_by_icao = {we.station.icao: we.target_date for we in weather_events}

        if stations and (
            self._last_metar_fetch is None
            or (now - self._last_metar_fetch).total_seconds() >= self._settings.metar_poll_interval_sec
        ):
            self._metar_cache = await self._metar.fetch_daily_summaries(
                stations=stations,
                target_dates_by_icao=dates_by_icao,
                hours=24,
            )
            self._last_metar_fetch = now

        if stations and (
            self._last_ensemble_fetch is None
            or (now - self._last_ensemble_fetch).total_seconds() >= self._settings.ensemble_poll_interval_sec
        ):
            self._ensemble_cache = await self._ensemble.fetch_ensembles(
                stations=stations,
                include_hrrr_for_us=True,
                forecast_days=3,
            )
            self._last_ensemble_fetch = now

        # 4. Fetch live CLOB orderbooks for active weather & top arb assets (bounded concurrency)
        asset_ids: set[str] = set()
        for we in weather_events:
            for bm in we.buckets:
                asset_ids.add(bm.market.yes_asset.primary_asset_id)
                asset_ids.add(bm.market.no_asset.primary_asset_id)
        for ev in arb_events[:25]:
            for mk in ev.markets:
                asset_ids.add(mk.yes_asset.primary_asset_id)
                asset_ids.add(mk.no_asset.primary_asset_id)

        open_orders = await self._repo.get_open_orders()
        for order in open_orders:
            asset_ids.add(order.asset_id)

        orderbooks = await self._fetch_orderbooks_bounded(asset_ids)

        # 5. Evaluate Engine 1 — Weather Mathematical Oracle
        global_brier = await self._repo.get_model_brier_averages(station_icao=None)
        oracle_results: list[WeatherOracleResultDTO] = []
        latest_fair_probs: dict[str, Decimal] = {}
        proposals = []

        for we in weather_events:
            station_brier = await self._repo.get_model_brier_averages(station_icao=we.station.icao)
            merged_brier = {**global_brier, **station_brier}
            res = self._weather_oracle.evaluate_event(
                weather_event=we,
                metar_summary=self._metar_cache.get(we.station.icao),
                ensemble_bundle=self._ensemble_cache.get(we.station.icao),
                orderbooks_by_asset=orderbooks,
                historical_brier=merged_brier,
                now_utc=now,
            )
            oracle_results.append(res)
            await self._repo.upsert_weather_snapshot(res)
            await self._repo.save_forecast_snapshot(res)
            for bv in res.bucket_valuations:
                latest_fair_probs[bv.market.market_id] = bv.fair_prob_yes
            proposals.extend(self._execution.build_weather_proposals(res, orderbooks))

        self._latest_oracle_results = oracle_results

        # 6. Maintain resting maker orders (paper queue fill / 20m expiry / >=3% fair shift requote)
        await self._execution.maintain_open_orders(
            open_orders=open_orders,
            orderbooks=orderbooks,
            latest_fair_probs_by_market=latest_fair_probs,
            now_utc=now,
        )

        # 7. Evaluate Engine 2 — Structural & Mathematical Arbitrage Scanner
        combined_arb_events = list(arb_events) + [we.event for we in weather_events]
        arb_opps = self._arb_scanner.scan_all(combined_arb_events, orderbooks, now_utc=now)
        if arb_opps:
            await self._repo.save_arb_opportunities(arb_opps)
            proposals.extend(self._execution.build_arb_proposals(arb_opps))

        # 8. Risk & Fractional Kelly Cluster Sizing + Execution
        open_positions = await self._repo.get_open_positions()
        refreshed_open_orders = await self._repo.get_open_orders()

        halted, pause_until, _ = self._risk_engine.check_drawdown_kill_switch(state, now_utc=now)
        if halted and pause_until is not None and state.paused_until_utc != pause_until:
            state = BotState(
                mode=state.mode,
                equity_usd=state.equity_usd,
                starting_day_equity_usd=state.starting_day_equity_usd,
                daily_realized_pnl_usd=state.daily_realized_pnl_usd,
                geoblock_status=state.geoblock_status,
                geoblock_country=state.geoblock_country,
                paused_until_utc=pause_until,
                manual_paused=state.manual_paused,
                ws_health="DRAWDOWN_PAUSED",
                last_scan_utc=now,
                last_error=state.last_error,
            )
            await self._repo.update_bot_state(state)

        sized = self._risk_engine.size_proposals(
            proposals=proposals,
            bot_state=state,
            open_positions=open_positions,
            open_orders=refreshed_open_orders,
            now_utc=now,
        )
        placed_orders, new_positions = await self._execution.execute_sized_trades(
            sized_trades=sized,
            orderbooks=orderbooks,
            now_utc=now,
        )

        # 9. Update state and equity ledger
        final_open_positions = await self._repo.get_open_positions()
        final_open_orders = await self._repo.get_open_orders()
        total_exp, _, _ = self._risk_engine.compute_exposure_maps(
            final_open_positions, final_open_orders
        )
        await self._repo.record_equity_point(
            equity_usd=state.equity_usd,
            open_exposure_usd=total_exp,
            realized_pnl_usd=state.daily_realized_pnl_usd,
            ts=now,
        )
        state = BotState(
            mode=state.mode,
            equity_usd=state.equity_usd,
            starting_day_equity_usd=state.starting_day_equity_usd,
            daily_realized_pnl_usd=state.daily_realized_pnl_usd,
            geoblock_status=state.geoblock_status,
            geoblock_country=state.geoblock_country,
            paused_until_utc=state.paused_until_utc,
            manual_paused=state.manual_paused,
            ws_health="POLLING_OK" if not halted else "PAUSED",
            last_scan_utc=now,
            last_error="",
        )
        await self._repo.update_bot_state(state)

        return {
            "weather_events": len(weather_events),
            "arb_opportunities": len(arb_opps),
            "proposals": len(proposals),
            "orders_placed": len(placed_orders),
            "positions_opened": len(new_positions),
        }

    async def _fetch_orderbooks_bounded(
        self, asset_ids: set[str], concurrency: int = 8
    ) -> dict[str, OrderBookDTO]:
        sem = asyncio.Semaphore(concurrency)
        books: dict[str, OrderBookDTO] = {}

        async def _worker(aid: str) -> None:
            if not aid:
                return
            async with sem:
                book = await self._clob.get_orderbook(aid)
                if book is not None:
                    books[aid] = book

        await asyncio.gather(*(_worker(aid) for aid in asset_ids))
        return books

    async def handle_c2_command(self, raw_command: str) -> str:
        """Process Telegram C2 commands (/status, /positions, /cities, /pause, /resume, /export)."""
        cmd = raw_command.strip().split()[0].lower()
        state = await self._repo.get_or_create_bot_state(
            default_mode=self._settings.execution_mode,
            initial_equity=self._settings.initial_paper_equity_usd,
        )
        if cmd == "/status":
            open_pos = await self._repo.get_open_positions()
            open_ord = await self._repo.get_open_orders()
            total_exp, _, _ = self._risk_engine.compute_exposure_maps(open_pos, open_ord)
            exp_pct = (total_exp / state.equity_usd * Decimal("100")) if state.equity_usd > ZERO else ZERO
            return (
                f"BOLT-PM STATUS\n"
                f"Mode: {state.mode.value} | Health: {state.ws_health}\n"
                f"Geoblock: {state.geoblock_status} ({state.geoblock_country or 'N/A'})\n"
                f"Equity: ${state.equity_usd:.2f} | Daily PnL: ${state.daily_realized_pnl_usd:+.2f}\n"
                f"Open Exposure: ${total_exp:.2f} ({exp_pct:.1f}%) | "
                f"Positions: {len(open_pos)} | Orders: {len(open_ord)}\n"
                f"Manual Pause: {state.manual_paused}"
            )
        if cmd == "/positions":
            open_pos = await self._repo.get_open_positions()
            if not open_pos:
                return "BOLT-PM POSITIONS: None open."
            lines = ["BOLT-PM OPEN POSITIONS:"]
            for p in open_pos[:12]:
                lines.append(
                    f"- {p.station_icao or p.event_id} {p.bucket_label} {p.trade_side.value} "
                    f"@ {p.avg_entry_price} x {p.shares}sh (${p.total_cost_usd})"
                )
            return "\n".join(lines)
        if cmd == "/cities":
            if not self._latest_oracle_results:
                return "BOLT-PM CITIES: No active weather oracle snapshots yet."
            lines = ["BOLT-PM WEATHER ORACLE MATRIX:"]
            for r in self._latest_oracle_results[:12]:
                obs = (
                    f"{r.metar_summary.observed_max_unit}{r.unit.value}"
                    if r.metar_summary and r.metar_summary.observed_max_unit is not None
                    else "N/A"
                )
                lines.append(
                    f"- {r.station.icao} ({r.station.city}) {r.target_date}: "
                    f"METAR={obs} Ens={r.ensemble_mean_unit}+/-{r.ensemble_std_unit} "
                    f"Best={r.best_bucket_label} Edge={r.best_net_edge:+.2%} [{r.action_signal.value}]"
                )
            return "\n".join(lines)
        if cmd == "/pause":
            updated = BotState(
                mode=state.mode,
                equity_usd=state.equity_usd,
                starting_day_equity_usd=state.starting_day_equity_usd,
                daily_realized_pnl_usd=state.daily_realized_pnl_usd,
                geoblock_status=state.geoblock_status,
                geoblock_country=state.geoblock_country,
                paused_until_utc=state.paused_until_utc,
                manual_paused=True,
                ws_health="PAUSED",
                last_scan_utc=state.last_scan_utc,
                last_error=state.last_error,
            )
            await self._repo.update_bot_state(updated)
            return "BOLT-PM C2: New entries PAUSED."
        if cmd == "/resume":
            updated = BotState(
                mode=state.mode,
                equity_usd=state.equity_usd,
                starting_day_equity_usd=state.starting_day_equity_usd,
                daily_realized_pnl_usd=state.daily_realized_pnl_usd,
                geoblock_status=state.geoblock_status,
                geoblock_country=state.geoblock_country,
                paused_until_utc=None,
                manual_paused=False,
                ws_health="POLLING_OK",
                last_scan_utc=state.last_scan_utc,
                last_error="",
            )
            await self._repo.update_bot_state(updated)
            return "BOLT-PM C2: Engine RESUMED."
        if cmd == "/export":
            all_pos = await self._repo.get_all_positions(limit=25)
            settled = [p for p in all_pos if p.status.value.startswith("SETTLED")]
            total_pnl = sum((p.realized_pnl_usd for p in settled), ZERO)
            return (
                f"BOLT-PM LEDGER EXPORT\n"
                f"Settled Trades (last 25): {len(settled)} | Realized PnL: ${total_pnl:+.2f}\n"
                f"DB Path: {self._settings.sqlite_db_path}"
            )
        return "BOLT-PM C2: Unknown command."
