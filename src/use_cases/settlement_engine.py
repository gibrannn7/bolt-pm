"""Automatic Paper Settlement & Per-Model Brier Score Calibration Engine."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from src.domain.dtos import BrierScoreRecordDTO
from src.domain.entities import (
    ONE,
    ZERO,
    BotState,
    Position,
    StationMetadata,
    TemperatureBucket,
    round_settlement_temp,
)
from src.domain.enums import ExecutionMode, PositionStatus, TemperatureUnit, TradeSide
from src.domain.interfaces import (
    IGammaClient,
    IMetarClient,
    INotifier,
    IStateRepository,
)
from src.use_cases.weather_oracle import compute_multiclass_brier_score

logger = logging.getLogger(__name__)
USD_QUANT = Decimal("0.01")


class SettlementEngine:
    """Settles expired PAPER weather positions using official METAR daily max + Gamma cross-check."""

    def __init__(
        self,
        *,
        metar_client: IMetarClient,
        gamma_client: IGammaClient,
        repository: IStateRepository,
        station_lookup: Callable[[str], Optional[StationMetadata]],
        bucket_parser: Callable[[str, TemperatureUnit], Optional[TemperatureBucket]],
        notifier: Optional[INotifier] = None,
        post_midnight_buffer_min: int = 90,
    ) -> None:
        self._metar = metar_client
        self._gamma = gamma_client
        self._repo = repository
        self._station_lookup = station_lookup
        self._bucket_parser = bucket_parser
        self._notifier = notifier
        self._buffer = timedelta(minutes=post_midnight_buffer_min)

    def is_eligible_for_settlement(
        self,
        station: StationMetadata,
        target_date: date,
        now_utc: datetime,
    ) -> bool:
        """True only after local midnight of target_date + configured buffer (default 90m)."""
        tz = ZoneInfo(station.timezone)
        midnight_after = datetime(
            target_date.year,
            target_date.month,
            target_date.day,
            0,
            0,
            tzinfo=tz,
        ) + timedelta(days=1)
        ready_at_utc = (midnight_after + self._buffer).astimezone(timezone.utc)
        return now_utc >= ready_at_utc

    async def settle_due_positions(
        self,
        bot_state: BotState,
        now_utc: Optional[datetime] = None,
    ) -> tuple[BotState, list[Position]]:
        """Settle all eligible OPEN PAPER weather positions and persist Brier scores."""
        now = now_utc or datetime.now(timezone.utc)
        open_positions = await self._repo.get_open_positions()
        if not open_positions:
            return bot_state, []

        # Collect eligible weather stations & target dates
        due_positions: list[tuple[Position, StationMetadata, date]] = []
        stations_to_query: dict[str, StationMetadata] = {}
        dates_by_icao: dict[str, date] = {}

        for pos in open_positions:
            if pos.mode != ExecutionMode.PAPER:
                continue
            if not pos.station_icao or not pos.target_date:
                continue
            station = self._station_lookup(pos.station_icao)
            if station is None:
                continue
            try:
                t_date = date.fromisoformat(pos.target_date)
            except ValueError:
                continue
            if self.is_eligible_for_settlement(station, t_date, now):
                due_positions.append((pos, station, t_date))
                stations_to_query[station.icao] = station
                dates_by_icao[station.icao] = t_date

        if not due_positions:
            return bot_state, []

        metar_summaries = await self._metar.fetch_daily_summaries(
            stations=list(stations_to_query.values()),
            target_dates_by_icao=dates_by_icao,
            hours=48,
        )

        # Cache Gamma event cross-check per event_id
        gamma_cache: dict[str, Optional[dict[str, Optional[str]]]] = {}
        settled: list[Position] = []
        equity = bot_state.equity_usd
        daily_pnl = bot_state.daily_realized_pnl_usd
        scored_station_dates: set[tuple[str, str]] = set()

        for pos, station, t_date in due_positions:
            summary = metar_summaries.get(station.icao)
            if summary is None or summary.observed_max_unit is None:
                logger.info(
                    "Deferring settlement for %s (%s): official METAR summary unavailable",
                    station.icao,
                    t_date.isoformat(),
                )
                continue

            # Cross-check Gamma resolved status if available
            if pos.event_id not in gamma_cache:
                ev = await self._gamma.fetch_event_by_id(pos.event_id)
                if ev is not None:
                    gamma_cache[pos.event_id] = {
                        mk.market_id: mk.winning_outcome for mk in ev.markets if mk.closed
                    }
                else:
                    gamma_cache[pos.event_id] = None

            bucket = self._bucket_parser(pos.bucket_label, station.unit)
            if bucket is None:
                continue

            settled_int = round_settlement_temp(summary.observed_max_unit)
            bucket_yes_won = bucket.contains_settled_int(settled_int)

            # Log cross-check discrepancy if Gamma has already resolved this market
            gamma_winners = gamma_cache.get(pos.event_id)
            if gamma_winners and pos.market_id in gamma_winners:
                gamma_win_str = gamma_winners[pos.market_id]
                if gamma_win_str in ("Yes", "No"):
                    gamma_yes_won = gamma_win_str == "Yes"
                    if gamma_yes_won != bucket_yes_won:
                        logger.warning(
                            "Settlement cross-check override for %s %s: METAR=%s vs Gamma=%s; using Gamma official resolution",
                            station.icao,
                            pos.bucket_label,
                            bucket_yes_won,
                            gamma_yes_won,
                        )
                        bucket_yes_won = gamma_yes_won

            position_won = (
                bucket_yes_won if pos.trade_side == TradeSide.BUY_YES else not bucket_yes_won
            )
            payout = (pos.shares * ONE).quantize(USD_QUANT, rounding=ROUND_HALF_UP) if position_won else ZERO
            realized_pnl = (payout - pos.total_cost_usd).quantize(USD_QUANT, rounding=ROUND_HALF_UP)

            pos.status = PositionStatus.SETTLED_WIN if position_won else PositionStatus.SETTLED_LOSS
            pos.settled_payout_usd = payout
            pos.realized_pnl_usd = realized_pnl
            pos.settlement_temp = summary.observed_max_unit
            pos.settled_at = now
            await self._repo.save_position(pos)

            equity = (equity + realized_pnl).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            daily_pnl = (daily_pnl + realized_pnl).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            settled.append(pos)

            # Score all forecast models for this (station, date) once
            sd_key = (station.icao, t_date.isoformat())
            if sd_key not in scored_station_dates:
                scored_station_dates.add(sd_key)
                await self._score_models_for_day(
                    station=station,
                    target_date=t_date,
                    settled_temp=summary.observed_max_unit,
                    settled_int=settled_int,
                    now_utc=now,
                )

            if self._notifier is not None:
                try:
                    await self._notifier.send_alert(
                        f"[BOLT-PM] SETTLED | {station.icao} ({t_date.isoformat()}) "
                        f"METAR Max={summary.observed_max_unit}{station.unit.value} | "
                        f"{pos.trade_side.value} {pos.bucket_label} -> {pos.status.value} | "
                        f"PnL=${realized_pnl:+.2f} | Equity=${equity:.2f}"
                    )
                except Exception as exc:
                    logger.debug("Settlement alert failed: %s", exc)

        updated_state = BotState(
            mode=bot_state.mode,
            equity_usd=equity,
            starting_day_equity_usd=bot_state.starting_day_equity_usd,
            daily_realized_pnl_usd=daily_pnl,
            geoblock_status=bot_state.geoblock_status,
            geoblock_country=bot_state.geoblock_country,
            paused_until_utc=bot_state.paused_until_utc,
            manual_paused=bot_state.manual_paused,
            ws_health=bot_state.ws_health,
            last_scan_utc=bot_state.last_scan_utc,
            last_error=bot_state.last_error,
        )
        if settled:
            await self._repo.update_bot_state(updated_state)
        return updated_state, settled

    async def _score_models_for_day(
        self,
        *,
        station: StationMetadata,
        target_date: date,
        settled_temp: Decimal,
        settled_int: int,
        now_utc: datetime,
    ) -> None:
        snapshot = await self._repo.get_forecast_snapshot(station.icao, target_date.isoformat())
        if not snapshot:
            return

        # Identify which bucket label won based on settled integer temperature
        winning_label = ""
        sample_dist = next(iter(snapshot.values()), {})
        for label in sample_dist.keys():
            parsed = self._bucket_parser(label, station.unit)
            if parsed is not None and parsed.contains_settled_int(settled_int):
                winning_label = label
                break
        if not winning_label:
            return

        records: list[BrierScoreRecordDTO] = []
        for model_name, probs in snapshot.items():
            score = compute_multiclass_brier_score(probs, winning_label)
            records.append(
                BrierScoreRecordDTO(
                    station_icao=station.icao,
                    target_date=target_date.isoformat(),
                    model_name=model_name,
                    brier_score=score,
                    settled_bucket=winning_label,
                    settled_temp=settled_temp,
                    scored_at_utc=now_utc,
                )
            )
        if records:
            await self._repo.save_brier_scores(records)
