"""Engine 2: Structural & Mathematical Arbitrage Scanner (NegRisk Complete-Set + Term-Structure)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import re
from typing import Mapping, Optional, Sequence

from src.domain.dtos import ArbLegDTO, ArbOpportunityDTO, OrderBookDTO
from src.domain.entities import (
    ONE,
    ZERO,
    PolymarketEvent,
    PolymarketMarket,
    compute_taker_fee_per_share,
)
from src.domain.enums import ArbType, TradeSide

PROB_QUANT = Decimal("0.0001")
USD_QUANT = Decimal("0.01")

_MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

# Matches date-deadline clauses such as "by December 31, 2026", "before March 15", "by 2026-12-31"
_DEADLINE_PATTERNS = (
    re.compile(
        r"\b(?:by|before|on or before)\s+(20\d{2})-(\d{2})-(\d{2})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:by|before|on or before)\s+"
        r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:by|before|in)\s+"
        r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\s+(20\d{2})\b",
        re.IGNORECASE,
    ),
)


def extract_deadline_and_stem(
    question: str,
    fallback_year: int = 2026,
) -> Optional[tuple[str, date]]:
    """Extract normalized proposition stem and deadline date from a cumulative deadline question.

    Example:
      'Will Ceasefire happen by March 31, 2026?' -> ('will ceasefire happen', date(2026, 3, 31))
      'Will Ceasefire happen by June 30, 2026?'  -> ('will ceasefire happen', date(2026, 6, 30))
    """
    text = question.strip()
    if not text:
        return None

    # Pattern 1: ISO date
    m = _DEADLINE_PATTERNS[0].search(text)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            stem = _normalize_stem(text[: m.start()] + " " + text[m.end() :])
            return (stem, d) if stem else None
        except ValueError:
            return None

    # Pattern 2: Month Day[, Year]
    m = _DEADLINE_PATTERNS[1].search(text)
    if m:
        month = _MONTH_MAP[m.group(1).lower()]
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else fallback_year
        try:
            d = date(year, month, day)
            stem = _normalize_stem(text[: m.start()] + " " + text[m.end() :])
            return (stem, d) if stem else None
        except ValueError:
            return None

    # Pattern 3: Month Year (anchored to last day of month)
    m = _DEADLINE_PATTERNS[2].search(text)
    if m:
        month = _MONTH_MAP[m.group(1).lower()]
        year = int(m.group(2))
        last_day = 28
        for candidate_day in (31, 30, 29, 28):
            try:
                date(year, month, candidate_day)
                last_day = candidate_day
                break
            except ValueError:
                continue
        d = date(year, month, last_day)
        stem = _normalize_stem(text[: m.start()] + " " + text[m.end() :])
        return (stem, d) if stem else None

    return None


def _normalize_stem(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", raw.lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _stable_arb_id(prefix: str, key: str) -> str:
    digest = hashlib.sha256(f"{prefix}:{key}".encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"


class StructuralArbitrageScanner:
    """Pure mathematical scanner for NegRisk complete-set and Term-Structure arbitrage."""

    def __init__(
        self,
        min_edge_buffer: Decimal = Decimal("0.015"),
        min_notional_usd: Decimal = Decimal("25.00"),
    ) -> None:
        self._min_edge_buffer = min_edge_buffer
        self._min_notional_usd = min_notional_usd

    @staticmethod
    def _lookup_book(
        orderbooks: Mapping[str, OrderBookDTO],
        primary_id: str,
        fallback_token_id: str,
    ) -> Optional[OrderBookDTO]:
        return orderbooks.get(primary_id) or orderbooks.get(fallback_token_id)

    def scan_negrisk_complete_set(
        self,
        event: PolymarketEvent,
        orderbooks: Mapping[str, OrderBookDTO],
        now_utc: Optional[datetime] = None,
    ) -> Optional[ArbOpportunityDTO]:
        """Detect NegRisk complete-set arbitrage: sum_i ask(YES_i) + fees < 1.00 - buffer.

        Enforces simultaneous verified top-of-book liquidity across EVERY outcome leg.
        """
        if not event.neg_risk or event.closed:
            return None
        active_markets = [m for m in event.markets if m.active and not m.closed]
        if len(active_markets) < 2:
            return None

        legs: list[ArbLegDTO] = []
        sum_ask = ZERO
        total_fees = ZERO
        min_avail_shares: Optional[Decimal] = None

        for mk in active_markets:
            book = self._lookup_book(
                orderbooks,
                mk.yes_asset.primary_asset_id,
                mk.yes_asset.token_id,
            )
            if book is None or book.best_ask is None or book.best_ask_size <= ZERO:
                # Fail-closed: every leg must have live ask liquidity to form a risk-free complete set
                return None

            ask_px = book.best_ask
            avail_sh = book.best_ask_size
            fee_sh = compute_taker_fee_per_share(ask_px, mk.category, mk.fee_rate_bps)

            sum_ask += ask_px
            total_fees += fee_sh
            if min_avail_shares is None or avail_sh < min_avail_shares:
                min_avail_shares = avail_sh

            legs.append(
                ArbLegDTO(
                    market_id=mk.market_id,
                    question=mk.group_item_title or mk.question,
                    asset_id=mk.yes_asset.primary_asset_id,
                    protocol_version=mk.protocol_version,
                    trade_side=TradeSide.BUY_YES,
                    best_ask=ask_px,
                    available_shares=avail_sh,
                    taker_fee_per_share=fee_sh,
                )
            )

        if min_avail_shares is None or min_avail_shares <= ZERO:
            return None

        net_edge = (ONE - sum_ask - total_fees).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
        if net_edge < self._min_edge_buffer:
            return None

        cost_per_set = sum_ask + total_fees
        max_notional = (min_avail_shares * cost_per_set).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        if max_notional < self._min_notional_usd:
            return None

        return ArbOpportunityDTO(
            arb_id=_stable_arb_id("NEGRISK", event.event_id),
            arb_type=ArbType.NEGRISK_COMPLETE_SET,
            event_id=event.event_id,
            title=event.title,
            category=event.category,
            legs=tuple(legs),
            sum_ask_cost=sum_ask.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
            total_fees_per_set=total_fees.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
            net_edge=net_edge,
            max_executable_sets=min_avail_shares.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            max_notional_usd=max_notional,
            detected_at_utc=now_utc or datetime.now(timezone.utc),
        )

    def scan_term_structure_monotonicity(
        self,
        events: Sequence[PolymarketEvent],
        orderbooks: Mapping[str, OrderBookDTO],
        now_utc: Optional[datetime] = None,
    ) -> list[ArbOpportunityDTO]:
        """Detect date-series monotonicity inversions: ask(YES_later) + ask(NO_earlier) + fees < 1.00 - buffer.

        Buying YES(later) + NO(earlier) yields guaranteed >= $1.00 payoff in all states
        (and $2.00 if the event happens strictly between Date_A and Date_B).
        """
        grouped: dict[str, list[tuple[date, PolymarketEvent, PolymarketMarket]]] = {}
        now = now_utc or datetime.now(timezone.utc)

        for ev in events:
            if ev.closed:
                continue
            for mk in ev.markets:
                if not mk.active or mk.closed:
                    continue
                fallback_yr = mk.end_date_utc.year if mk.end_date_utc else now.year
                parsed = extract_deadline_and_stem(mk.question, fallback_year=fallback_yr)
                if parsed is None:
                    continue
                stem, deadline = parsed
                # Group by (event_category, normalized proposition stem) to prevent cross-topic false matches
                key = f"{ev.category.value}:{stem}"
                grouped.setdefault(key, []).append((deadline, ev, mk))

        opportunities: list[ArbOpportunityDTO] = []
        for stem_key, items in grouped.items():
            if len(items) < 2:
                continue
            items.sort(key=lambda x: x[0])

            for i in range(len(items)):
                d_early, ev_early, mk_early = items[i]
                for j in range(i + 1, len(items)):
                    d_late, ev_late, mk_late = items[j]
                    if d_late <= d_early or mk_early.market_id == mk_late.market_id:
                        continue

                    no_early_book = self._lookup_book(
                        orderbooks,
                        mk_early.no_asset.primary_asset_id,
                        mk_early.no_asset.token_id,
                    )
                    yes_late_book = self._lookup_book(
                        orderbooks,
                        mk_late.yes_asset.primary_asset_id,
                        mk_late.yes_asset.token_id,
                    )
                    if (
                        no_early_book is None
                        or yes_late_book is None
                        or no_early_book.best_ask is None
                        or yes_late_book.best_ask is None
                        or no_early_book.best_ask_size <= ZERO
                        or yes_late_book.best_ask_size <= ZERO
                    ):
                        continue

                    ask_no_early = no_early_book.best_ask
                    ask_yes_late = yes_late_book.best_ask
                    fee_no = compute_taker_fee_per_share(
                        ask_no_early, mk_early.category, mk_early.fee_rate_bps
                    )
                    fee_yes = compute_taker_fee_per_share(
                        ask_yes_late, mk_late.category, mk_late.fee_rate_bps
                    )

                    sum_ask = ask_yes_late + ask_no_early
                    total_fees = fee_yes + fee_no
                    net_edge = (ONE - sum_ask - total_fees).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
                    if net_edge < self._min_edge_buffer:
                        continue

                    exec_sets = min(no_early_book.best_ask_size, yes_late_book.best_ask_size)
                    max_notional = (exec_sets * (sum_ask + total_fees)).quantize(
                        USD_QUANT, rounding=ROUND_HALF_UP
                    )
                    if max_notional < self._min_notional_usd:
                        continue

                    leg_no = ArbLegDTO(
                        market_id=mk_early.market_id,
                        question=f"NO: {mk_early.question}",
                        asset_id=mk_early.no_asset.primary_asset_id,
                        protocol_version=mk_early.protocol_version,
                        trade_side=TradeSide.BUY_NO,
                        best_ask=ask_no_early,
                        available_shares=no_early_book.best_ask_size,
                        taker_fee_per_share=fee_no,
                    )
                    leg_yes = ArbLegDTO(
                        market_id=mk_late.market_id,
                        question=f"YES: {mk_late.question}",
                        asset_id=mk_late.yes_asset.primary_asset_id,
                        protocol_version=mk_late.protocol_version,
                        trade_side=TradeSide.BUY_YES,
                        best_ask=ask_yes_late,
                        available_shares=yes_late_book.best_ask_size,
                        taker_fee_per_share=fee_yes,
                    )

                    pair_key = f"{mk_early.market_id}:{mk_late.market_id}"
                    opportunities.append(
                        ArbOpportunityDTO(
                            arb_id=_stable_arb_id("TERM", pair_key),
                            arb_type=ArbType.TERM_STRUCTURE_MONOTONICITY,
                            event_id=ev_early.event_id,
                            title=f"{ev_early.title} ({d_early.isoformat()} vs {d_late.isoformat()})",
                            category=ev_early.category,
                            legs=(leg_no, leg_yes),
                            sum_ask_cost=sum_ask.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
                            total_fees_per_set=total_fees.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
                            net_edge=net_edge,
                            max_executable_sets=exec_sets.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                            max_notional_usd=max_notional,
                            detected_at_utc=now,
                        )
                    )

        opportunities.sort(key=lambda o: o.net_edge, reverse=True)
        return opportunities

    def scan_all(
        self,
        events: Sequence[PolymarketEvent],
        orderbooks: Mapping[str, OrderBookDTO],
        now_utc: Optional[datetime] = None,
    ) -> list[ArbOpportunityDTO]:
        """Run both NegRisk Complete-Set and Term-Structure Monotonicity scans."""
        now = now_utc or datetime.now(timezone.utc)
        results: list[ArbOpportunityDTO] = []
        for ev in events:
            opp = self.scan_negrisk_complete_set(ev, orderbooks, now_utc=now)
            if opp is not None:
                results.append(opp)
        results.extend(self.scan_term_structure_monotonicity(events, orderbooks, now_utc=now))
        results.sort(key=lambda o: o.net_edge, reverse=True)
        return results
