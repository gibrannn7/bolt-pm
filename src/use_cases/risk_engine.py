"""Engine 3: Risk Guardrails & Fractional Kelly Cluster Sizing Engine (pure Decimal math)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Optional, Sequence

from src.domain.dtos import SizedTradeDTO, TradeProposalDTO
from src.domain.entities import ONE, ZERO, BotState, Order, Position
from src.domain.enums import OrderStatus, OrderType, PositionStatus

FRAC_QUANT = Decimal("0.0001")
USD_QUANT = Decimal("0.01")
SHARES_QUANT = Decimal("0.01")


def compute_binary_kelly_fraction(fair_prob: Decimal, effective_cost: Decimal) -> Decimal:
    """Exact binary Kelly fraction: f* = (p - c) / (1 - c) for buying a $1 binary contract at cost c."""
    if effective_cost <= ZERO or effective_cost >= ONE:
        return ZERO
    if fair_prob <= effective_cost:
        return ZERO
    f_star = (fair_prob - effective_cost) / (ONE - effective_cost)
    return max(ZERO, min(ONE, f_star)).quantize(FRAC_QUANT, rounding=ROUND_HALF_UP)


class RiskKellyEngine:
    """Enforces quantitative edge gates, 0.25x Kelly sizing, cluster/portfolio caps, and drawdown kill-switch."""

    def __init__(
        self,
        *,
        kelly_fraction: Decimal = Decimal("0.25"),
        min_maker_edge: Decimal = Decimal("0.08"),
        min_taker_edge: Decimal = Decimal("0.10"),
        min_model_prob: Decimal = Decimal("0.12"),
        dead_bucket_min_no_prob: Decimal = Decimal("0.96"),
        dead_bucket_max_no_ask: Decimal = Decimal("0.92"),
        min_arb_edge_buffer: Decimal = Decimal("0.015"),
        max_single_bucket_pct: Decimal = Decimal("0.03"),
        max_event_cluster_pct: Decimal = Decimal("0.07"),
        max_portfolio_exposure_pct: Decimal = Decimal("0.45"),
        min_book_depth_usd: Decimal = Decimal("25.00"),
        daily_drawdown_limit_pct: Decimal = Decimal("0.08"),
        drawdown_pause_hours: int = 12,
        min_order_notional_usd: Decimal = Decimal("5.00"),
    ) -> None:
        self._kelly_fraction = kelly_fraction
        self._min_maker_edge = min_maker_edge
        self._min_taker_edge = min_taker_edge
        self._min_model_prob = min_model_prob
        self._dead_bucket_min_no_prob = dead_bucket_min_no_prob
        self._dead_bucket_max_no_ask = dead_bucket_max_no_ask
        self._min_arb_edge_buffer = min_arb_edge_buffer
        self._max_single_bucket_pct = max_single_bucket_pct
        self._max_event_cluster_pct = max_event_cluster_pct
        self._max_portfolio_exposure_pct = max_portfolio_exposure_pct
        self._min_book_depth_usd = min_book_depth_usd
        self._daily_drawdown_limit_pct = daily_drawdown_limit_pct
        self._drawdown_pause_hours = drawdown_pause_hours
        self._min_order_notional_usd = min_order_notional_usd

    def check_drawdown_kill_switch(
        self,
        bot_state: BotState,
        now_utc: Optional[datetime] = None,
    ) -> tuple[bool, Optional[datetime], str]:
        """Return (is_halted, pause_until_utc, reason) if daily realized drawdown hits -8% or manual pause active."""
        now = now_utc or datetime.now(timezone.utc)
        if bot_state.manual_paused:
            return True, bot_state.paused_until_utc, "Manual C2 pause active"
        if bot_state.paused_until_utc is not None and now < bot_state.paused_until_utc:
            return True, bot_state.paused_until_utc, f"Drawdown pause active until {bot_state.paused_until_utc.isoformat()}"
        if bot_state.starting_day_equity_usd > ZERO:
            dd_ratio = bot_state.daily_realized_pnl_usd / bot_state.starting_day_equity_usd
            if dd_ratio <= -self._daily_drawdown_limit_pct:
                pause_until = now + timedelta(hours=self._drawdown_pause_hours)
                return (
                    True,
                    pause_until,
                    f"Daily drawdown kill-switch triggered ({dd_ratio:.2%} <= -{self._daily_drawdown_limit_pct:.2%})",
                )
        return False, None, ""

    @staticmethod
    def compute_exposure_maps(
        open_positions: Sequence[Position],
        open_orders: Sequence[Order],
    ) -> tuple[Decimal, dict[str, Decimal], dict[str, Decimal]]:
        """Compute (total_exposure_usd, by_event_usd, by_market_usd) across open positions and resting orders."""
        total = ZERO
        by_event: dict[str, Decimal] = {}
        by_market: dict[str, Decimal] = {}

        for pos in open_positions:
            if pos.status != PositionStatus.OPEN:
                continue
            cost = pos.total_cost_usd
            total += cost
            by_event[pos.event_id] = by_event.get(pos.event_id, ZERO) + cost
            by_market[pos.market_id] = by_market.get(pos.market_id, ZERO) + cost

        for order in open_orders:
            if order.status not in (OrderStatus.OPEN, OrderStatus.PARTIAL):
                continue
            remaining_shares = max(ZERO, order.shares - order.filled_shares)
            rem_cost = (remaining_shares * order.limit_price).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            total += rem_cost
            by_event[order.event_id] = by_event.get(order.event_id, ZERO) + rem_cost
            by_market[order.market_id] = by_market.get(order.market_id, ZERO) + rem_cost

        return total, by_event, by_market

    def _validate_edge_gate(self, proposal: TradeProposalDTO) -> Optional[str]:
        """Validate quantitative edge and minimum probability gates."""
        if proposal.exec_price <= ZERO or proposal.exec_price >= ONE:
            return f"Invalid execution price {proposal.exec_price}"

        if proposal.visible_depth_usd < self._min_book_depth_usd:
            return (
                f"Insufficient book depth ${proposal.visible_depth_usd:.2f} "
                f"< ${self._min_book_depth_usd:.2f}"
            )

        if proposal.is_arb_leg:
            if proposal.net_edge < self._min_arb_edge_buffer:
                return f"Arb net edge {proposal.net_edge} < {self._min_arb_edge_buffer}"
            return None

        # Dead-bucket BUY NO lock-in exception
        if proposal.is_dead_bucket:
            if proposal.fair_prob < self._dead_bucket_min_no_prob:
                return (
                    f"Dead-bucket NO prob {proposal.fair_prob} < "
                    f"{self._dead_bucket_min_no_prob}"
                )
            if proposal.exec_price > self._dead_bucket_max_no_ask:
                return (
                    f"Dead-bucket NO ask {proposal.exec_price} > "
                    f"{self._dead_bucket_max_no_ask}"
                )
            if proposal.net_edge < Decimal("0.04"):
                return f"Dead-bucket net edge {proposal.net_edge} < 0.04"
            return None

        # Standard Weather Maker / Taker / Lock-In directional trade
        if proposal.fair_prob < self._min_model_prob:
            return f"Model probability {proposal.fair_prob} < min {self._min_model_prob}"

        if proposal.order_type == OrderType.GTC:
            if proposal.net_edge < self._min_maker_edge:
                return f"Maker net edge {proposal.net_edge} < {self._min_maker_edge}"
        else:
            if proposal.net_edge < self._min_taker_edge:
                return f"Taker net edge {proposal.net_edge} < {self._min_taker_edge}"

        return None

    def size_proposals(
        self,
        *,
        proposals: Sequence[TradeProposalDTO],
        bot_state: BotState,
        open_positions: Sequence[Position],
        open_orders: Sequence[Order],
        now_utc: Optional[datetime] = None,
    ) -> list[SizedTradeDTO]:
        """Evaluate and size a batch of proposals respecting bucket, cluster, and portfolio caps."""
        equity = bot_state.equity_usd
        halted, _, halt_reason = self.check_drawdown_kill_switch(bot_state, now_utc=now_utc)
        if halted or equity <= ZERO:
            reason = halt_reason or "Zero equity"
            return [SizedTradeDTO(proposal=p, approved=False, reject_reason=reason) for p in proposals]

        total_exp, event_exp, market_exp = self.compute_exposure_maps(open_positions, open_orders)

        max_bucket_usd = (equity * self._max_single_bucket_pct).quantize(USD_QUANT, rounding=ROUND_DOWN)
        max_event_usd = (equity * self._max_event_cluster_pct).quantize(USD_QUANT, rounding=ROUND_DOWN)
        max_portfolio_usd = (equity * self._max_portfolio_exposure_pct).quantize(USD_QUANT, rounding=ROUND_DOWN)

        # Rank highest net-edge proposals first so scarce cluster/portfolio room goes to strongest edge
        indexed = sorted(
            enumerate(proposals),
            key=lambda item: (item[1].is_arb_leg, item[1].is_metar_lock_in, item[1].net_edge),
            reverse=True,
        )
        results: dict[int, SizedTradeDTO] = {}

        for orig_idx, prop in indexed:
            gate_err = self._validate_edge_gate(prop)
            if gate_err:
                results[orig_idx] = SizedTradeDTO(proposal=prop, approved=False, reject_reason=gate_err)
                continue

            effective_cost = prop.exec_price + prop.fee_per_share
            if prop.is_arb_leg:
                # Risk-free arb uses bucket cap scaled directly up to available depth
                raw_kelly = ONE
                scaled_kelly = self._max_single_bucket_pct
            else:
                raw_kelly = compute_binary_kelly_fraction(prop.fair_prob, effective_cost)
                scaled_kelly = (raw_kelly * self._kelly_fraction).quantize(
                    FRAC_QUANT, rounding=ROUND_HALF_UP
                )

            if scaled_kelly <= ZERO:
                results[orig_idx] = SizedTradeDTO(
                    proposal=prop,
                    approved=False,
                    reject_reason="Kelly fraction <= 0 after fees",
                )
                continue

            kelly_stake = (equity * scaled_kelly).quantize(USD_QUANT, rounding=ROUND_DOWN)
            rem_bucket = max(ZERO, max_bucket_usd - market_exp.get(prop.market_id, ZERO))
            rem_event = max(ZERO, max_event_usd - event_exp.get(prop.event_id, ZERO))
            rem_portfolio = max(ZERO, max_portfolio_usd - total_exp)

            # Cap stake by Kelly, bucket cap, event cluster cap, portfolio cap, and visible depth
            approved_stake = min(
                kelly_stake,
                rem_bucket,
                rem_event,
                rem_portfolio,
                prop.visible_depth_usd,
            ).quantize(USD_QUANT, rounding=ROUND_DOWN)

            if approved_stake < self._min_order_notional_usd:
                reason = (
                    "Cap reached"
                    if min(rem_bucket, rem_event, rem_portfolio) < self._min_order_notional_usd
                    else f"Stake ${approved_stake:.2f} below min notional ${self._min_order_notional_usd:.2f}"
                )
                results[orig_idx] = SizedTradeDTO(
                    proposal=prop,
                    approved=False,
                    reject_reason=reason,
                    raw_kelly_fraction=raw_kelly,
                    scaled_kelly_fraction=scaled_kelly,
                )
                continue

            shares = (approved_stake / effective_cost).quantize(SHARES_QUANT, rounding=ROUND_DOWN)
            if shares <= ZERO:
                results[orig_idx] = SizedTradeDTO(
                    proposal=prop,
                    approved=False,
                    reject_reason="Computed shares <= 0",
                )
                continue

            actual_stake = (shares * effective_cost).quantize(USD_QUANT, rounding=ROUND_HALF_UP)

            # Reserve exposure immediately for subsequent proposals in the same batch/cluster
            total_exp += actual_stake
            event_exp[prop.event_id] = event_exp.get(prop.event_id, ZERO) + actual_stake
            market_exp[prop.market_id] = market_exp.get(prop.market_id, ZERO) + actual_stake

            results[orig_idx] = SizedTradeDTO(
                proposal=prop,
                approved=True,
                raw_kelly_fraction=raw_kelly,
                scaled_kelly_fraction=scaled_kelly,
                stake_usd=actual_stake,
                shares=shares,
            )

        return [results[i] for i in range(len(proposals))]
