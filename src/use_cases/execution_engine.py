"""Maker-first Execution Engine supporting PAPER CLOB simulator and LIVE Protocol V1/V2."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Mapping, Optional, Sequence
import uuid

from src.domain.dtos import (
    ArbOpportunityDTO,
    OrderBookDTO,
    SizedTradeDTO,
    TradeProposalDTO,
    WeatherOracleResultDTO,
)
from src.domain.entities import (
    ZERO,
    Order,
    Position,
    compute_taker_fee_per_share,
)
from src.domain.enums import (
    ArbType,
    ExecutionMode,
    MarketCategory,
    OrderStatus,
    OrderType,
    PositionStatus,
    StrategyType,
    TradeSide,
)
from src.domain.interfaces import IClobClient, INotifier, IStateRepository
from src.use_cases.paper_simulator import PaperOrderbookSimulator

logger = logging.getLogger(__name__)
USD_QUANT = Decimal("0.01")


class ExecutionEngine:
    """Orchestrates Maker-first order placement, requotes/cancellations, and fills."""

    def __init__(
        self,
        *,
        mode: ExecutionMode,
        clob_client: IClobClient,
        repository: IStateRepository,
        notifier: Optional[INotifier] = None,
        min_maker_edge: Decimal = Decimal("0.08"),
        min_taker_edge: Decimal = Decimal("0.10"),
        max_maker_order_age_min: int = 20,
        maker_requote_fair_shift: Decimal = Decimal("0.03"),
    ) -> None:
        self._mode = mode
        self._clob = clob_client
        self._repo = repository
        self._notifier = notifier
        self._min_maker_edge = min_maker_edge
        self._min_taker_edge = min_taker_edge
        self._max_maker_order_age = timedelta(minutes=max_maker_order_age_min)
        self._requote_shift = maker_requote_fair_shift
        self._sim = PaperOrderbookSimulator()

    def build_weather_proposals(
        self,
        oracle_result: WeatherOracleResultDTO,
        orderbooks: Mapping[str, OrderBookDTO],
    ) -> list[TradeProposalDTO]:
        """Convert WeatherOracleResultDTO bucket valuations into Maker-first or Lock-In Taker proposals."""
        proposals: list[TradeProposalDTO] = []
        station_icao = oracle_result.station.icao
        target_date_str = oracle_result.target_date.isoformat()

        for bv in oracle_result.bucket_valuations:
            mk = bv.market
            if mk.closed or not mk.active:
                continue

            yes_id = mk.yes_asset.primary_asset_id
            no_id = mk.no_asset.primary_asset_id
            yes_book = orderbooks.get(yes_id) or orderbooks.get(mk.yes_asset.token_id)
            no_book = orderbooks.get(no_id) or orderbooks.get(mk.no_asset.token_id)

            # Case 1: Dead-Bucket METAR Lock-In -> immediate BUY NO FAK taker
            if bv.is_dead_bucket and bv.is_metar_lock_in and bv.market_best_ask_no is not None:
                ask_no = bv.market_best_ask_no
                fee_no = compute_taker_fee_per_share(ask_no, MarketCategory.WEATHER, mk.fee_rate_bps)
                depth_no = (
                    no_book.ask_depth_usd_at_or_below(ask_no)
                    if no_book is not None
                    else (
                        yes_book.bid_depth_usd_at_or_above(Decimal("1") - ask_no)
                        if yes_book is not None
                        else ZERO
                    )
                )
                proposals.append(
                    TradeProposalDTO(
                        strategy=StrategyType.WEATHER_DEAD_BUCKET_NO,
                        category=MarketCategory.WEATHER,
                        event_id=mk.event_id,
                        market_id=mk.market_id,
                        asset_id=no_id,
                        protocol_version=mk.protocol_version,
                        station_icao=station_icao,
                        target_date=target_date_str,
                        bucket_label=bv.bucket.label,
                        trade_side=TradeSide.BUY_NO,
                        order_type=OrderType.FAK,
                        fair_prob=bv.fair_prob_no,
                        exec_price=ask_no,
                        fee_per_share=fee_no,
                        net_edge=bv.taker_edge_no,
                        visible_depth_usd=depth_no,
                        tick_size=no_book.tick_size if no_book else mk.tick_size,
                        is_dead_bucket=True,
                        is_metar_lock_in=True,
                        notes="Dead-bucket METAR lower-bound lock-in BUY NO",
                    )
                )
                continue

            # Case 2: High-Certainty METAR Lock-In BUY YES -> immediate FAK taker
            if (
                not bv.is_dead_bucket
                and bv.is_metar_lock_in
                and bv.market_best_ask_yes is not None
                and yes_book is not None
            ):
                ask_yes = bv.market_best_ask_yes
                fee_yes = compute_taker_fee_per_share(ask_yes, MarketCategory.WEATHER, mk.fee_rate_bps)
                depth_yes = yes_book.ask_depth_usd_at_or_below(ask_yes)
                proposals.append(
                    TradeProposalDTO(
                        strategy=StrategyType.WEATHER_METAR_LOCKIN,
                        category=MarketCategory.WEATHER,
                        event_id=mk.event_id,
                        market_id=mk.market_id,
                        asset_id=yes_id,
                        protocol_version=mk.protocol_version,
                        station_icao=station_icao,
                        target_date=target_date_str,
                        bucket_label=bv.bucket.label,
                        trade_side=TradeSide.BUY_YES,
                        order_type=OrderType.FAK,
                        fair_prob=bv.fair_prob_yes,
                        exec_price=ask_yes,
                        fee_per_share=fee_yes,
                        net_edge=bv.taker_edge_yes,
                        visible_depth_usd=depth_yes,
                        tick_size=yes_book.tick_size,
                        is_dead_bucket=False,
                        is_metar_lock_in=True,
                        notes="METAR sensor lock-in immediate taker",
                    )
                )
                continue

            # Case 3: Standard Maker-First GTC passive limit order (0% fee)
            if not bv.is_dead_bucket and yes_book is not None:
                quote = self._sim.select_passive_maker_price(
                    book=yes_book,
                    fair_prob=bv.fair_prob_yes,
                    min_maker_edge=self._min_maker_edge,
                )
                if quote is None:
                    continue
                limit_px, _ = quote
                net_edge = (bv.fair_prob_yes - limit_px).quantize(Decimal("0.0001"))
                # Verify real liquidity exists near top of book (ask + bid depth)
                top_depth = (
                    (yes_book.best_ask * yes_book.best_ask_size if yes_book.best_ask else ZERO)
                    + (yes_book.best_bid * yes_book.best_bid_size if yes_book.best_bid else ZERO)
                )
                proposals.append(
                    TradeProposalDTO(
                        strategy=StrategyType.WEATHER_MAKER,
                        category=MarketCategory.WEATHER,
                        event_id=mk.event_id,
                        market_id=mk.market_id,
                        asset_id=yes_id,
                        protocol_version=mk.protocol_version,
                        station_icao=station_icao,
                        target_date=target_date_str,
                        bucket_label=bv.bucket.label,
                        trade_side=TradeSide.BUY_YES,
                        order_type=OrderType.GTC,
                        fair_prob=bv.fair_prob_yes,
                        exec_price=limit_px,
                        fee_per_share=ZERO,
                        net_edge=net_edge,
                        visible_depth_usd=top_depth,
                        tick_size=yes_book.tick_size,
                        is_dead_bucket=False,
                        is_metar_lock_in=False,
                        notes="Passive GTC maker edge (0% fee)",
                    )
                )

        return proposals

    @staticmethod
    def build_arb_proposals(opportunities: Sequence[ArbOpportunityDTO]) -> list[TradeProposalDTO]:
        """Convert detected atomic structural arbitrage opportunities into FAK proposals."""
        proposals: list[TradeProposalDTO] = []
        for opp in opportunities:
            strat = (
                StrategyType.ARB_NEGRISK_COMPLETE_SET
                if opp.arb_type == ArbType.NEGRISK_COMPLETE_SET
                else StrategyType.ARB_TERM_STRUCTURE
            )
            for leg in opp.legs:
                proposals.append(
                    TradeProposalDTO(
                        strategy=strat,
                        category=opp.category,
                        event_id=opp.event_id,
                        market_id=leg.market_id,
                        asset_id=leg.asset_id,
                        protocol_version=leg.protocol_version,
                        station_icao=None,
                        target_date=None,
                        bucket_label=leg.question[:60],
                        trade_side=leg.trade_side,
                        order_type=OrderType.FAK,
                        fair_prob=Decimal("1.0000"),
                        exec_price=leg.best_ask,
                        fee_per_share=leg.taker_fee_per_share,
                        net_edge=opp.net_edge,
                        visible_depth_usd=(leg.best_ask * leg.available_shares).quantize(USD_QUANT),
                        is_arb_leg=True,
                        notes=f"Structural arb {opp.arb_id} ({opp.arb_type.value})",
                    )
                )
        return proposals

    async def maintain_open_orders(
        self,
        *,
        open_orders: Sequence[Order],
        orderbooks: Mapping[str, OrderBookDTO],
        latest_fair_probs_by_market: Mapping[str, Decimal],
        now_utc: Optional[datetime] = None,
    ) -> list[Position]:
        """Check resting maker orders for paper fills, age expiry (>20m), or >=3% fair-prob requotes."""
        now = now_utc or datetime.now(timezone.utc)
        created_positions: list[Position] = []

        for order in open_orders:
            if order.status not in (OrderStatus.OPEN, OrderStatus.PARTIAL):
                continue

            book = orderbooks.get(order.asset_id)
            # 1. Check realistic paper maker fill BEFORE cancelling
            if self._mode == ExecutionMode.PAPER and book is not None and order.order_type == OrderType.GTC:
                fill = self._sim.check_resting_maker_fill(order, book)
                if fill.filled and fill.filled_shares > ZERO:
                    order.filled_shares += fill.filled_shares
                    order.avg_fill_price = fill.avg_fill_price
                    order.fee_usd += fill.fee_usd
                    order.updated_at = now
                    order.notes = fill.reason
                    if order.filled_shares >= order.shares:
                        order.status = OrderStatus.FILLED
                    else:
                        order.status = OrderStatus.PARTIAL
                    await self._repo.save_order(order)

                    pos = await self._open_or_merge_position(
                        order=order,
                        filled_shares=fill.filled_shares,
                        fill_price=fill.avg_fill_price,
                        fee_usd=fill.fee_usd,
                        fair_prob=latest_fair_probs_by_market.get(order.market_id, order.fair_prob_at_entry),
                        now_utc=now,
                    )
                    created_positions.append(pos)
                    await self._emit_alert(
                        f"[BOLT-PM] MAKER FILLED | {order.station_icao or order.event_id} "
                        f"{order.bucket_label} {order.trade_side.value} @ {fill.avg_fill_price} "
                        f"x {fill.filled_shares} sh (fee $0.00)"
                    )
                    continue

            # 2. Check staleness / age expiry (> MAX_MAKER_ORDER_AGE_MIN)
            age = now - order.created_at
            latest_fair = latest_fair_probs_by_market.get(order.market_id)
            fair_shift = (
                abs(latest_fair - order.fair_prob_at_entry)
                if latest_fair is not None
                else ZERO
            )

            cancel_reason = ""
            if age > self._max_maker_order_age:
                cancel_reason = f"Aged {int(age.total_seconds() // 60)}m > {int(self._max_maker_order_age.total_seconds() // 60)}m limit"
            elif fair_shift >= self._requote_shift:
                cancel_reason = (
                    f"Fair probability shifted by {fair_shift:.4f} "
                    f"(entry={order.fair_prob_at_entry:.4f} -> now={latest_fair:.4f}); requoting"
                )

            if cancel_reason:
                if self._mode == ExecutionMode.LIVE and order.external_id:
                    await self._clob.cancel_live_order(order.external_id)
                order.status = OrderStatus.EXPIRED if age > self._max_maker_order_age else OrderStatus.CANCELLED
                order.updated_at = now
                order.notes = cancel_reason
                await self._repo.save_order(order)
                logger.info("Cancelled resting maker order %s: %s", order.order_id, cancel_reason)

        return created_positions

    async def execute_sized_trades(
        self,
        *,
        sized_trades: Sequence[SizedTradeDTO],
        orderbooks: Mapping[str, OrderBookDTO],
        now_utc: Optional[datetime] = None,
    ) -> tuple[list[Order], list[Position]]:
        """Execute approved trades in PAPER or LIVE mode and persist orders/positions."""
        now = now_utc or datetime.now(timezone.utc)
        placed_orders: list[Order] = []
        opened_positions: list[Position] = []

        for sized in sized_trades:
            if not sized.approved or sized.shares <= ZERO:
                continue
            prop = sized.proposal
            book = orderbooks.get(prop.asset_id)
            order_id = f"ORD-{uuid.uuid4().hex[:12].upper()}"

            if self._mode == ExecutionMode.LIVE:
                resp = await self._clob.post_live_order(
                    asset_id=prop.asset_id,
                    protocol_version=prop.protocol_version,
                    price=prop.exec_price,
                    shares=sized.shares,
                    order_type=prop.order_type,
                    tick_size=prop.tick_size,
                )
                ext_id = str(resp.get("orderID") or resp.get("id") or order_id)
                order = Order(
                    order_id=order_id,
                    external_id=ext_id,
                    mode=ExecutionMode.LIVE,
                    strategy=prop.strategy,
                    protocol_version=prop.protocol_version,
                    event_id=prop.event_id,
                    market_id=prop.market_id,
                    asset_id=prop.asset_id,
                    station_icao=prop.station_icao,
                    target_date=prop.target_date,
                    bucket_label=prop.bucket_label,
                    trade_side=prop.trade_side,
                    order_type=prop.order_type,
                    limit_price=prop.exec_price,
                    fair_prob_at_entry=prop.fair_prob,
                    shares=sized.shares,
                    status=OrderStatus.OPEN,
                    created_at=now,
                    updated_at=now,
                    notes=prop.notes,
                )
                await self._repo.save_order(order)
                placed_orders.append(order)
                await self._emit_alert(
                    f"[BOLT-PM] LIVE ORDER POSTED | {prop.strategy.value} | "
                    f"{prop.station_icao or prop.event_id} {prop.bucket_label} "
                    f"{prop.trade_side.value} {prop.order_type.value} @ {prop.exec_price} x {sized.shares} sh"
                )
                continue

            # PAPER MODE execution
            if prop.order_type == OrderType.FAK:
                if book is None:
                    continue
                fill = self._sim.simulate_taker_fill(
                    book=book,
                    target_shares=sized.shares,
                    max_price=prop.exec_price,
                    category=prop.category,
                )
                if not fill.filled or fill.filled_shares <= ZERO:
                    continue

                order = Order(
                    order_id=order_id,
                    external_id=f"PAPER-{order_id}",
                    mode=ExecutionMode.PAPER,
                    strategy=prop.strategy,
                    protocol_version=prop.protocol_version,
                    event_id=prop.event_id,
                    market_id=prop.market_id,
                    asset_id=prop.asset_id,
                    station_icao=prop.station_icao,
                    target_date=prop.target_date,
                    bucket_label=prop.bucket_label,
                    trade_side=prop.trade_side,
                    order_type=OrderType.FAK,
                    limit_price=prop.exec_price,
                    fair_prob_at_entry=prop.fair_prob,
                    shares=sized.shares,
                    filled_shares=fill.filled_shares,
                    avg_fill_price=fill.avg_fill_price,
                    fee_usd=fill.fee_usd,
                    status=OrderStatus.FILLED,
                    created_at=now,
                    updated_at=now,
                    notes=prop.notes,
                )
                await self._repo.save_order(order)
                placed_orders.append(order)

                pos = await self._open_or_merge_position(
                    order=order,
                    filled_shares=fill.filled_shares,
                    fill_price=fill.avg_fill_price,
                    fee_usd=fill.fee_usd,
                    fair_prob=prop.fair_prob,
                    now_utc=now,
                )
                opened_positions.append(pos)
                label = "METAR LOCK-IN FILLED" if prop.is_metar_lock_in else "TAKER FILLED"
                await self._emit_alert(
                    f"[BOLT-PM] {label} | {prop.strategy.value} | "
                    f"{prop.station_icao or prop.event_id} {prop.bucket_label} "
                    f"{prop.trade_side.value} @ {fill.avg_fill_price} x {fill.filled_shares} sh "
                    f"(fee ${fill.fee_usd})"
                )
            else:
                # Passive GTC Maker Order -> enters resting queue, waits for subsequent live ask cross
                queue_ahead = (
                    sum((lvl.size for lvl in book.bids if lvl.price >= prop.exec_price), ZERO)
                    if book is not None
                    else ZERO
                )
                order = Order(
                    order_id=order_id,
                    external_id=f"PAPER-{order_id}",
                    mode=ExecutionMode.PAPER,
                    strategy=prop.strategy,
                    protocol_version=prop.protocol_version,
                    event_id=prop.event_id,
                    market_id=prop.market_id,
                    asset_id=prop.asset_id,
                    station_icao=prop.station_icao,
                    target_date=prop.target_date,
                    bucket_label=prop.bucket_label,
                    trade_side=prop.trade_side,
                    order_type=OrderType.GTC,
                    limit_price=prop.exec_price,
                    fair_prob_at_entry=prop.fair_prob,
                    shares=sized.shares,
                    queue_ahead_shares=queue_ahead,
                    status=OrderStatus.OPEN,
                    created_at=now,
                    updated_at=now,
                    notes=prop.notes,
                )
                await self._repo.save_order(order)
                placed_orders.append(order)
                await self._emit_alert(
                    f"[BOLT-PM] MAKER ORDER POSTED | {prop.station_icao or prop.event_id} "
                    f"{prop.bucket_label} {prop.trade_side.value} @ {prop.exec_price} x {sized.shares} sh "
                    f"| Fair {prop.fair_prob} | Edge {prop.net_edge}"
                )

        return placed_orders, opened_positions

    async def _open_or_merge_position(
        self,
        *,
        order: Order,
        filled_shares: Decimal,
        fill_price: Decimal,
        fee_usd: Decimal,
        fair_prob: Decimal,
        now_utc: datetime,
    ) -> Position:
        total_cost = (filled_shares * fill_price + fee_usd).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        pos = Position(
            position_id=f"POS-{uuid.uuid4().hex[:12].upper()}",
            mode=order.mode,
            strategy=order.strategy,
            event_id=order.event_id,
            market_id=order.market_id,
            asset_id=order.asset_id,
            station_icao=order.station_icao,
            target_date=order.target_date,
            bucket_label=order.bucket_label,
            trade_side=order.trade_side,
            shares=filled_shares,
            avg_entry_price=fill_price,
            total_cost_usd=total_cost,
            entry_fee_usd=fee_usd,
            current_fair_prob=fair_prob,
            current_mark_price=fill_price,
            status=PositionStatus.OPEN,
            opened_at=now_utc,
        )
        await self._repo.save_position(pos)
        return pos

    async def _emit_alert(self, message: str) -> None:
        if self._notifier is not None:
            try:
                await self._notifier.send_alert(message)
            except Exception as exc:
                logger.debug("Notifier alert failed: %s", exc)
