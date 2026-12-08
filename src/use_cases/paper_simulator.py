"""Realistic CLOB Orderbook Paper Fill Simulator (0% Maker Queue + Exact Taker Walk)."""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Optional

from src.domain.dtos import OrderBookDTO, SimulatedFillDTO
from src.domain.entities import (
    ONE,
    ZERO,
    Order,
    compute_taker_fee_per_share,
)
from src.domain.enums import MarketCategory

PRICE_QUANT = Decimal("0.0001")
USD_QUANT = Decimal("0.01")
SHARES_QUANT = Decimal("0.01")


class PaperOrderbookSimulator:
    """Simulates realistic Polymarket CLOB execution against live /book depth.

    - Passive Maker (GTC):
      Never crosses the ask on placement; records queue depth ahead at limit price.
      Marks filled ONLY when subsequent live book best_ask crosses <= order.limit_price
      OR last_trade_price prints strictly <= order.limit_price. Fee is strictly $0.00 (0%).
    - Immediate Taker (FAK):
      Walks visible asks ascending up to limit_price, computes exact VWAP fill price,
      respects visible liquidity depth, and applies exact category taker fee:
      fee_per_share = factor * p * (1 - p).
    """

    @staticmethod
    def select_passive_maker_price(
        *,
        book: OrderBookDTO,
        fair_prob: Decimal,
        min_maker_edge: Decimal,
    ) -> Optional[tuple[Decimal, Decimal]]:
        """Compute passive GTC maker bid price and queue depth ahead.

        Returns (limit_price, queue_ahead_shares) or None if no valid passive quote exists.
        """
        tick = book.tick_size if book.tick_size > ZERO else Decimal("0.01")
        best_bid = book.best_bid
        best_ask = book.best_ask

        if best_bid is None and best_ask is None:
            return None

        if best_bid is not None and best_ask is not None:
            spread = best_ask - best_bid
            if spread > tick:
                # Improve best bid by 1 tick (front of queue, zero queue ahead)
                candidate = best_bid + tick
            else:
                # Spread is 1 tick; join best bid passively
                candidate = best_bid
        elif best_bid is not None:
            candidate = best_bid
        else:
            assert best_ask is not None
            candidate = max(tick, best_ask - tick)

        # Enforce strict edge ceiling: limit_price <= fair_prob - min_maker_edge
        max_edge_price = (fair_prob - min_maker_edge).quantize(tick, rounding=ROUND_DOWN)
        limit_price = min(candidate, max_edge_price)

        # Must remain strictly passive (< best_ask) so it never pays taker fees
        if best_ask is not None and limit_price >= best_ask:
            limit_price = best_ask - tick

        # Quantize to valid tick grid in (0, 1)
        limit_price = (limit_price // tick) * tick
        if limit_price <= ZERO or limit_price >= ONE:
            return None
        if (fair_prob - limit_price) < min_maker_edge:
            return None

        # Compute visible queue depth ahead at our exact price level
        queue_ahead = sum(
            (lvl.size for lvl in book.bids if lvl.price >= limit_price),
            ZERO,
        )
        return limit_price.quantize(PRICE_QUANT, rounding=ROUND_HALF_UP), queue_ahead

    @staticmethod
    def check_resting_maker_fill(
        order: Order,
        live_book: OrderBookDTO,
    ) -> SimulatedFillDTO:
        """Evaluate whether a resting passive GTC maker order filled against a new live book tick.

        Strict fill condition:
        1. Live best_ask <= order.limit_price (market crossed through our resting bid), OR
        2. Live last_trade_price <= order.limit_price (a print traded at or through our bid
           when we were at/above top of queue).
        Maker fee is strictly 0%.
        """
        remaining = max(ZERO, order.shares - order.filled_shares)
        if remaining <= ZERO:
            return SimulatedFillDTO(filled=False, reason="Order already filled")

        # Condition 1: Live book best ask crosses our passive limit bid
        if live_book.best_ask is not None and live_book.best_ask <= order.limit_price:
            avail_at_or_below = sum(
                (lvl.size for lvl in live_book.asks if lvl.price <= order.limit_price),
                ZERO,
            )
            fill_qty = min(remaining, avail_at_or_below).quantize(SHARES_QUANT, rounding=ROUND_DOWN)
            if fill_qty > ZERO:
                return SimulatedFillDTO(
                    filled=True,
                    filled_shares=fill_qty,
                    avg_fill_price=order.limit_price,
                    fee_usd=ZERO,
                    reason=f"Live ask {live_book.best_ask} crossed passive limit {order.limit_price}",
                )

        # Condition 2: Trade print strictly through our resting limit price
        if (
            live_book.last_trade_price is not None
            and live_book.last_trade_price < order.limit_price
        ):
            return SimulatedFillDTO(
                filled=True,
                filled_shares=remaining.quantize(SHARES_QUANT, rounding=ROUND_DOWN),
                avg_fill_price=order.limit_price,
                fee_usd=ZERO,
                reason=f"Trade printed at {live_book.last_trade_price} through limit {order.limit_price}",
            )

        return SimulatedFillDTO(filled=False, reason="Resting passively in queue")

    @staticmethod
    def simulate_taker_fill(
        *,
        book: OrderBookDTO,
        target_shares: Decimal,
        max_price: Decimal,
        category: MarketCategory,
        fee_rate_bps: Optional[int] = None,
    ) -> SimulatedFillDTO:
        """Walk live orderbook asks ascending up to max_price and apply exact category taker fee."""
        if target_shares <= ZERO or not book.asks:
            return SimulatedFillDTO(filled=False, reason="Empty ask book or non-positive shares")

        remaining = target_shares
        filled_total = ZERO
        cost_total = ZERO
        fee_total = ZERO

        for level in book.asks:
            if level.price > max_price:
                break
            take = min(remaining, level.size)
            if take <= ZERO:
                continue
            fee_per_sh = compute_taker_fee_per_share(level.price, category, fee_rate_bps)
            filled_total += take
            cost_total += take * level.price
            fee_total += take * fee_per_sh
            remaining -= take
            if remaining <= ZERO:
                break

        if filled_total <= ZERO:
            return SimulatedFillDTO(
                filled=False,
                reason=f"No ask liquidity at or below {max_price}",
            )

        avg_px = (cost_total / filled_total).quantize(PRICE_QUANT, rounding=ROUND_HALF_UP)
        return SimulatedFillDTO(
            filled=True,
            filled_shares=filled_total.quantize(SHARES_QUANT, rounding=ROUND_DOWN),
            avg_fill_price=avg_px,
            fee_usd=fee_total.quantize(USD_QUANT, rounding=ROUND_HALF_UP),
            reason="Simulated FAK ask walk",
        )
