"""Async SQLite WAL repository implementing IStateRepository."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from typing import Optional, Sequence

from src.domain.dtos import (
    ArbOpportunityDTO,
    BrierScoreRecordDTO,
    WeatherOracleResultDTO,
)
from src.domain.entities import BotState, Order, Position
from src.domain.enums import (
    ExecutionMode,
    OrderStatus,
    OrderType,
    PositionStatus,
    ProtocolVersion,
    StrategyType,
    TradeSide,
)
from src.domain.interfaces import IStateRepository
from src.infrastructure.persistence.sqlite_db import SCHEMA_SQL, SqliteConnectionFactory


def _dt_to_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _iso_to_dt(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    parsed = datetime.fromisoformat(val)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class SqliteStateRepository(IStateRepository):
    """Concrete SQLite WAL implementation of IStateRepository."""

    def __init__(self, db_path: str) -> None:
        self._factory = SqliteConnectionFactory(db_path)

    async def init_schema(self) -> None:
        conn = await self._factory.open_rw()
        try:
            await conn.executescript(SCHEMA_SQL)
            await conn.commit()
        finally:
            await conn.close()

    async def get_or_create_bot_state(
        self, default_mode: str, initial_equity: Decimal
    ) -> BotState:
        conn = await self._factory.open_rw()
        try:
            async with conn.execute("SELECT * FROM bot_state WHERE id = 1") as cur:
                row = await cur.fetchone()
            if row is None:
                now_iso = _dt_to_iso(datetime.now(timezone.utc))
                await conn.execute(
                    """
                    INSERT INTO bot_state (
                        id, mode, equity_usd, starting_day_equity_usd,
                        daily_realized_pnl_usd, geoblock_status, geoblock_country,
                        paused_until_utc, manual_paused, ws_health, last_scan_utc, last_error
                    ) VALUES (1, ?, ?, ?, '0.00', 'UNKNOWN', '', NULL, 0, 'INITIALIZING', ?, '')
                    """,
                    (default_mode, str(initial_equity), str(initial_equity), now_iso),
                )
                await conn.commit()
                return BotState(
                    mode=ExecutionMode(default_mode),
                    equity_usd=initial_equity,
                    starting_day_equity_usd=initial_equity,
                    daily_realized_pnl_usd=Decimal("0.00"),
                    geoblock_status="UNKNOWN",
                    geoblock_country="",
                    paused_until_utc=None,
                    manual_paused=False,
                    ws_health="INITIALIZING",
                    last_scan_utc=datetime.now(timezone.utc),
                    last_error="",
                )
            return BotState(
                mode=ExecutionMode(row["mode"]),
                equity_usd=Decimal(row["equity_usd"]),
                starting_day_equity_usd=Decimal(row["starting_day_equity_usd"]),
                daily_realized_pnl_usd=Decimal(row["daily_realized_pnl_usd"]),
                geoblock_status=row["geoblock_status"],
                geoblock_country=row["geoblock_country"],
                paused_until_utc=_iso_to_dt(row["paused_until_utc"]),
                manual_paused=bool(row["manual_paused"]),
                ws_health=row["ws_health"],
                last_scan_utc=_iso_to_dt(row["last_scan_utc"]),
                last_error=row["last_error"],
            )
        finally:
            await conn.close()

    async def update_bot_state(self, state: BotState) -> None:
        conn = await self._factory.open_rw()
        try:
            await conn.execute(
                """
                INSERT INTO bot_state (
                    id, mode, equity_usd, starting_day_equity_usd, daily_realized_pnl_usd,
                    geoblock_status, geoblock_country, paused_until_utc, manual_paused,
                    ws_health, last_scan_utc, last_error
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    mode=excluded.mode,
                    equity_usd=excluded.equity_usd,
                    starting_day_equity_usd=excluded.starting_day_equity_usd,
                    daily_realized_pnl_usd=excluded.daily_realized_pnl_usd,
                    geoblock_status=excluded.geoblock_status,
                    geoblock_country=excluded.geoblock_country,
                    paused_until_utc=excluded.paused_until_utc,
                    manual_paused=excluded.manual_paused,
                    ws_health=excluded.ws_health,
                    last_scan_utc=excluded.last_scan_utc,
                    last_error=excluded.last_error
                """,
                (
                    state.mode.value,
                    str(state.equity_usd),
                    str(state.starting_day_equity_usd),
                    str(state.daily_realized_pnl_usd),
                    state.geoblock_status,
                    state.geoblock_country,
                    _dt_to_iso(state.paused_until_utc),
                    1 if state.manual_paused else 0,
                    state.ws_health,
                    _dt_to_iso(state.last_scan_utc),
                    state.last_error,
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def record_equity_point(
        self,
        equity_usd: Decimal,
        open_exposure_usd: Decimal,
        realized_pnl_usd: Decimal,
        ts: datetime,
    ) -> None:
        conn = await self._factory.open_rw()
        try:
            await conn.execute(
                """
                INSERT INTO equity_ledger (timestamp_utc, equity_usd, open_exposure_usd, realized_pnl_usd)
                VALUES (?, ?, ?, ?)
                """,
                (
                    _dt_to_iso(ts),
                    str(equity_usd),
                    str(open_exposure_usd),
                    str(realized_pnl_usd),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def upsert_weather_snapshot(self, result: WeatherOracleResultDTO) -> None:
        buckets_payload = [
            {
                "market_id": bv.market.market_id,
                "label": bv.bucket.label,
                "fair_prob_yes": str(bv.fair_prob_yes),
                "market_mid_yes": str(bv.market_mid_yes),
                "best_bid_yes": str(bv.market_best_bid_yes) if bv.market_best_bid_yes is not None else None,
                "best_ask_yes": str(bv.market_best_ask_yes) if bv.market_best_ask_yes is not None else None,
                "best_ask_no": str(bv.market_best_ask_no) if bv.market_best_ask_no is not None else None,
                "maker_edge_yes": str(bv.maker_edge_yes),
                "taker_edge_yes": str(bv.taker_edge_yes),
                "taker_edge_no": str(bv.taker_edge_no),
                "is_dead_bucket": bv.is_dead_bucket,
                "is_metar_lock_in": bv.is_metar_lock_in,
                "per_model_probs": {k: str(v) for k, v in bv.per_model_probs.items()},
            }
            for bv in result.bucket_valuations
        ]
        weights_payload = {k: str(v) for k, v in result.model_weights.items()}
        metar = result.metar_summary
        conn = await self._factory.open_rw()
        try:
            await conn.execute(
                """
                INSERT INTO weather_snapshots (
                    station_icao, target_date, event_id, city, local_time_iso, unit,
                    metar_obs_max, metar_latest_temp, metar_obs_time, metar_obs_count,
                    ensemble_mean, ensemble_std, ensemble_members, hrrr_used,
                    best_bucket_label, best_market_price, best_fair_prob, best_net_edge,
                    action_signal, model_weights_json, buckets_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(station_icao, target_date) DO UPDATE SET
                    event_id=excluded.event_id,
                    city=excluded.city,
                    local_time_iso=excluded.local_time_iso,
                    unit=excluded.unit,
                    metar_obs_max=excluded.metar_obs_max,
                    metar_latest_temp=excluded.metar_latest_temp,
                    metar_obs_time=excluded.metar_obs_time,
                    metar_obs_count=excluded.metar_obs_count,
                    ensemble_mean=excluded.ensemble_mean,
                    ensemble_std=excluded.ensemble_std,
                    ensemble_members=excluded.ensemble_members,
                    hrrr_used=excluded.hrrr_used,
                    best_bucket_label=excluded.best_bucket_label,
                    best_market_price=excluded.best_market_price,
                    best_fair_prob=excluded.best_fair_prob,
                    best_net_edge=excluded.best_net_edge,
                    action_signal=excluded.action_signal,
                    model_weights_json=excluded.model_weights_json,
                    buckets_json=excluded.buckets_json,
                    updated_at=excluded.updated_at
                """,
                (
                    result.station.icao,
                    result.target_date.isoformat(),
                    result.event_id,
                    result.station.city,
                    result.local_time_iso,
                    result.unit.value,
                    str(metar.observed_max_unit) if metar and metar.observed_max_unit is not None else None,
                    str(metar.latest_temp_unit) if metar and metar.latest_temp_unit is not None else None,
                    _dt_to_iso(metar.latest_obs_utc) if metar else None,
                    metar.observation_count if metar else 0,
                    str(result.ensemble_mean_unit),
                    str(result.ensemble_std_unit),
                    result.ensemble_member_count,
                    1 if result.hrrr_used else 0,
                    result.best_bucket_label,
                    str(result.best_market_price),
                    str(result.best_fair_prob),
                    str(result.best_net_edge),
                    result.action_signal.value,
                    json.dumps(weights_payload),
                    json.dumps(buckets_payload),
                    _dt_to_iso(result.computed_at_utc),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def save_forecast_snapshot(self, result: WeatherOracleResultDTO) -> None:
        """Persist first pre-settlement model probability vectors for fair Brier scoring."""
        per_model: dict[str, dict[str, str]] = {}
        per_model["ensemble_oracle"] = {}
        per_model["market_baseline"] = {}

        for bv in result.bucket_valuations:
            label = bv.bucket.label
            per_model["ensemble_oracle"][label] = str(bv.fair_prob_yes)
            per_model["market_baseline"][label] = str(bv.market_mid_yes)
            for model_name, prob in bv.per_model_probs.items():
                per_model.setdefault(model_name, {})[label] = str(prob)

        conn = await self._factory.open_rw()
        try:
            # Keep earliest pre-settlement forecast snapshot (INSERT OR IGNORE)
            # so intraday lock-in does not leak hindsight into pre-day Brier scoring.
            await conn.execute(
                """
                INSERT OR IGNORE INTO forecast_snapshots (
                    station_icao, target_date, per_model_probs_json, captured_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    result.station.icao,
                    result.target_date.isoformat(),
                    json.dumps(per_model),
                    _dt_to_iso(result.computed_at_utc),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    async def get_forecast_snapshot(
        self, station_icao: str, target_date: str
    ) -> Optional[dict[str, dict[str, Decimal]]]:
        conn = await self._factory.open_rw()
        try:
            async with conn.execute(
                """
                SELECT per_model_probs_json FROM forecast_snapshots
                WHERE station_icao = ? AND target_date = ?
                """,
                (station_icao, target_date),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return None
            raw = json.loads(row["per_model_probs_json"])
            return {
                model_name: {label: Decimal(prob) for label, prob in dist.items()}
                for model_name, dist in raw.items()
            }
        finally:
            await conn.close()

    async def save_arb_opportunities(
        self, opportunities: Sequence[ArbOpportunityDTO]
    ) -> None:
        conn = await self._factory.open_rw()
        try:
            for opp in opportunities:
                legs_json = json.dumps(
                    [
                        {
                            "market_id": leg.market_id,
                            "question": leg.question,
                            "asset_id": leg.asset_id,
                            "protocol_version": leg.protocol_version.value,
                            "trade_side": leg.trade_side.value,
                            "best_ask": str(leg.best_ask),
                            "available_shares": str(leg.available_shares),
                            "taker_fee_per_share": str(leg.taker_fee_per_share),
                        }
                        for leg in opp.legs
                    ]
                )
                await conn.execute(
                    """
                    INSERT INTO arb_opportunities (
                        arb_id, arb_type, event_id, title, category, legs_json,
                        sum_ask_cost, total_fees_per_set, net_edge,
                        max_executable_sets, max_notional_usd, detected_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(arb_id) DO UPDATE SET
                        legs_json=excluded.legs_json,
                        sum_ask_cost=excluded.sum_ask_cost,
                        total_fees_per_set=excluded.total_fees_per_set,
                        net_edge=excluded.net_edge,
                        max_executable_sets=excluded.max_executable_sets,
                        max_notional_usd=excluded.max_notional_usd,
                        detected_at=excluded.detected_at
                    """,
                    (
                        opp.arb_id,
                        opp.arb_type.value,
                        opp.event_id,
                        opp.title,
                        opp.category.value,
                        legs_json,
                        str(opp.sum_ask_cost),
                        str(opp.total_fees_per_set),
                        str(opp.net_edge),
                        str(opp.max_executable_sets),
                        str(opp.max_notional_usd),
                        _dt_to_iso(opp.detected_at_utc),
                    ),
                )
            await conn.commit()
        finally:
            await conn.close()

    async def save_order(self, order: Order) -> None:
        conn = await self._factory.open_rw()
        try:
            await conn.execute(
                """
                INSERT INTO orders (
                    order_id, external_id, mode, strategy, protocol_version,
                    event_id, market_id, asset_id, station_icao, target_date,
                    bucket_label, trade_side, order_type, limit_price,
                    fair_prob_at_entry, shares, filled_shares, avg_fill_price,
                    fee_usd, queue_ahead_shares, status, created_at, updated_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    external_id=excluded.external_id,
                    filled_shares=excluded.filled_shares,
                    avg_fill_price=excluded.avg_fill_price,
                    fee_usd=excluded.fee_usd,
                    queue_ahead_shares=excluded.queue_ahead_shares,
                    status=excluded.status,
                    updated_at=excluded.updated_at,
                    notes=excluded.notes
                """,
                (
                    order.order_id,
                    order.external_id,
                    order.mode.value,
                    order.strategy.value,
                    order.protocol_version.value,
                    order.event_id,
                    order.market_id,
                    order.asset_id,
                    order.station_icao,
                    order.target_date,
                    order.bucket_label,
                    order.trade_side.value,
                    order.order_type.value,
                    str(order.limit_price),
                    str(order.fair_prob_at_entry),
                    str(order.shares),
                    str(order.filled_shares),
                    str(order.avg_fill_price),
                    str(order.fee_usd),
                    str(order.queue_ahead_shares),
                    order.status.value,
                    _dt_to_iso(order.created_at),
                    _dt_to_iso(order.updated_at),
                    order.notes,
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    def _row_to_order(self, row: object) -> Order:
        return Order(
            order_id=row["order_id"],  # type: ignore[index]
            external_id=row["external_id"],  # type: ignore[index]
            mode=ExecutionMode(row["mode"]),  # type: ignore[index]
            strategy=StrategyType(row["strategy"]),  # type: ignore[index]
            protocol_version=ProtocolVersion(row["protocol_version"]),  # type: ignore[index]
            event_id=row["event_id"],  # type: ignore[index]
            market_id=row["market_id"],  # type: ignore[index]
            asset_id=row["asset_id"],  # type: ignore[index]
            station_icao=row["station_icao"],  # type: ignore[index]
            target_date=row["target_date"],  # type: ignore[index]
            bucket_label=row["bucket_label"],  # type: ignore[index]
            trade_side=TradeSide(row["trade_side"]),  # type: ignore[index]
            order_type=OrderType(row["order_type"]),  # type: ignore[index]
            limit_price=Decimal(row["limit_price"]),  # type: ignore[index]
            fair_prob_at_entry=Decimal(row["fair_prob_at_entry"]),  # type: ignore[index]
            shares=Decimal(row["shares"]),  # type: ignore[index]
            filled_shares=Decimal(row["filled_shares"]),  # type: ignore[index]
            avg_fill_price=Decimal(row["avg_fill_price"]),  # type: ignore[index]
            fee_usd=Decimal(row["fee_usd"]),  # type: ignore[index]
            queue_ahead_shares=Decimal(row["queue_ahead_shares"]),  # type: ignore[index]
            status=OrderStatus(row["status"]),  # type: ignore[index]
            created_at=_iso_to_dt(row["created_at"]) or datetime.now(timezone.utc),  # type: ignore[index]
            updated_at=_iso_to_dt(row["updated_at"]) or datetime.now(timezone.utc),  # type: ignore[index]
            notes=row["notes"],  # type: ignore[index]
        )

    async def get_open_orders(self) -> list[Order]:
        conn = await self._factory.open_rw()
        try:
            async with conn.execute(
                "SELECT * FROM orders WHERE status IN ('OPEN', 'PARTIAL') ORDER BY created_at ASC"
            ) as cur:
                rows = await cur.fetchall()
            return [self._row_to_order(r) for r in rows]
        finally:
            await conn.close()

    async def save_position(self, position: Position) -> None:
        conn = await self._factory.open_rw()
        try:
            await conn.execute(
                """
                INSERT INTO positions (
                    position_id, mode, strategy, event_id, market_id, asset_id,
                    station_icao, target_date, bucket_label, trade_side, shares,
                    avg_entry_price, total_cost_usd, entry_fee_usd, current_fair_prob,
                    current_mark_price, status, settled_payout_usd, realized_pnl_usd,
                    settlement_temp, opened_at, settled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(position_id) DO UPDATE SET
                    shares=excluded.shares,
                    avg_entry_price=excluded.avg_entry_price,
                    total_cost_usd=excluded.total_cost_usd,
                    entry_fee_usd=excluded.entry_fee_usd,
                    current_fair_prob=excluded.current_fair_prob,
                    current_mark_price=excluded.current_mark_price,
                    status=excluded.status,
                    settled_payout_usd=excluded.settled_payout_usd,
                    realized_pnl_usd=excluded.realized_pnl_usd,
                    settlement_temp=excluded.settlement_temp,
                    settled_at=excluded.settled_at
                """,
                (
                    position.position_id,
                    position.mode.value,
                    position.strategy.value,
                    position.event_id,
                    position.market_id,
                    position.asset_id,
                    position.station_icao,
                    position.target_date,
                    position.bucket_label,
                    position.trade_side.value,
                    str(position.shares),
                    str(position.avg_entry_price),
                    str(position.total_cost_usd),
                    str(position.entry_fee_usd),
                    str(position.current_fair_prob),
                    str(position.current_mark_price),
                    position.status.value,
                    str(position.settled_payout_usd),
                    str(position.realized_pnl_usd),
                    str(position.settlement_temp) if position.settlement_temp is not None else None,
                    _dt_to_iso(position.opened_at),
                    _dt_to_iso(position.settled_at),
                ),
            )
            await conn.commit()
        finally:
            await conn.close()

    def _row_to_position(self, row: object) -> Position:
        return Position(
            position_id=row["position_id"],  # type: ignore[index]
            mode=ExecutionMode(row["mode"]),  # type: ignore[index]
            strategy=StrategyType(row["strategy"]),  # type: ignore[index]
            event_id=row["event_id"],  # type: ignore[index]
            market_id=row["market_id"],  # type: ignore[index]
            asset_id=row["asset_id"],  # type: ignore[index]
            station_icao=row["station_icao"],  # type: ignore[index]
            target_date=row["target_date"],  # type: ignore[index]
            bucket_label=row["bucket_label"],  # type: ignore[index]
            trade_side=TradeSide(row["trade_side"]),  # type: ignore[index]
            shares=Decimal(row["shares"]),  # type: ignore[index]
            avg_entry_price=Decimal(row["avg_entry_price"]),  # type: ignore[index]
            total_cost_usd=Decimal(row["total_cost_usd"]),  # type: ignore[index]
            entry_fee_usd=Decimal(row["entry_fee_usd"]),  # type: ignore[index]
            current_fair_prob=Decimal(row["current_fair_prob"]),  # type: ignore[index]
            current_mark_price=Decimal(row["current_mark_price"]),  # type: ignore[index]
            status=PositionStatus(row["status"]),  # type: ignore[index]
            settled_payout_usd=Decimal(row["settled_payout_usd"]),  # type: ignore[index]
            realized_pnl_usd=Decimal(row["realized_pnl_usd"]),  # type: ignore[index]
            settlement_temp=Decimal(row["settlement_temp"]) if row["settlement_temp"] is not None else None,  # type: ignore[index]
            opened_at=_iso_to_dt(row["opened_at"]) or datetime.now(timezone.utc),  # type: ignore[index]
            settled_at=_iso_to_dt(row["settled_at"]),  # type: ignore[index]
        )

    async def get_open_positions(self) -> list[Position]:
        conn = await self._factory.open_rw()
        try:
            async with conn.execute(
                "SELECT * FROM positions WHERE status = 'OPEN' ORDER BY opened_at DESC"
            ) as cur:
                rows = await cur.fetchall()
            return [self._row_to_position(r) for r in rows]
        finally:
            await conn.close()

    async def get_all_positions(self, limit: int = 200) -> list[Position]:
        conn = await self._factory.open_rw()
        try:
            async with conn.execute(
                "SELECT * FROM positions ORDER BY opened_at DESC LIMIT ?",
                (limit,),
            ) as cur:
                rows = await cur.fetchall()
            return [self._row_to_position(r) for r in rows]
        finally:
            await conn.close()

    async def save_brier_scores(
        self, records: Sequence[BrierScoreRecordDTO]
    ) -> None:
        conn = await self._factory.open_rw()
        try:
            for rec in records:
                await conn.execute(
                    """
                    INSERT INTO brier_scores (
                        station_icao, target_date, model_name, brier_score,
                        settled_bucket, settled_temp, scored_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(station_icao, target_date, model_name) DO UPDATE SET
                        brier_score=excluded.brier_score,
                        settled_bucket=excluded.settled_bucket,
                        settled_temp=excluded.settled_temp,
                        scored_at=excluded.scored_at
                    """,
                    (
                        rec.station_icao,
                        rec.target_date,
                        rec.model_name,
                        str(rec.brier_score),
                        rec.settled_bucket,
                        str(rec.settled_temp),
                        _dt_to_iso(rec.scored_at_utc),
                    ),
                )
            await conn.commit()
        finally:
            await conn.close()

    async def get_model_brier_averages(
        self, station_icao: Optional[str] = None
    ) -> dict[str, Decimal]:
        conn = await self._factory.open_rw()
        try:
            if station_icao:
                sql = """
                    SELECT model_name, AVG(CAST(brier_score AS REAL)) AS avg_brier
                    FROM brier_scores
                    WHERE station_icao = ?
                    GROUP BY model_name
                """
                params: tuple[object, ...] = (station_icao,)
            else:
                sql = """
                    SELECT model_name, AVG(CAST(brier_score AS REAL)) AS avg_brier
                    FROM brier_scores
                    GROUP BY model_name
                """
                params = ()
            async with conn.execute(sql, params) as cur:
                rows = await cur.fetchall()
            result: dict[str, Decimal] = {}
            for row in rows:
                if row["avg_brier"] is not None:
                    result[row["model_name"]] = Decimal(f"{float(row['avg_brier']):.6f}")
            return result
        finally:
            await conn.close()
