"""Unit tests for Engine 2: NegRisk Complete-Set & Term-Structure Monotonicity Arbitrage."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from src.domain.dtos import OrderBookDTO, OrderBookLevelDTO
from src.domain.entities import (
    MarketOutcomeAsset,
    PolymarketEvent,
    PolymarketMarket,
)
from src.domain.enums import ArbType, MarketCategory, ProtocolVersion
from src.use_cases.structural_arb import (
    StructuralArbitrageScanner,
    extract_deadline_and_stem,
)


def _mk(
    mid: str,
    eid: str,
    q: str,
    cat: MarketCategory,
    neg_risk: bool = True,
) -> PolymarketMarket:
    return PolymarketMarket(
        market_id=mid,
        condition_id=f"c-{mid}",
        event_id=eid,
        question=q,
        group_item_title=q,
        description=q,
        category=cat,
        end_date_utc=datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc),
        active=True,
        closed=False,
        neg_risk=neg_risk,
        protocol_version=ProtocolVersion.V2,
        collateral_symbol="pUSD",
        yes_asset=MarketOutcomeAsset("Yes", f"y-{mid}", f"y-{mid}", ProtocolVersion.V2),
        no_asset=MarketOutcomeAsset("No", f"n-{mid}", f"n-{mid}", ProtocolVersion.V2),
    )


def test_negrisk_complete_set_arb_geopolitics_zero_fee() -> None:
    markets = (
        _mk("m1", "ev-geo", "Outcome A", MarketCategory.GEOPOLITICS),
        _mk("m2", "ev-geo", "Outcome B", MarketCategory.GEOPOLITICS),
        _mk("m3", "ev-geo", "Outcome C", MarketCategory.GEOPOLITICS),
    )
    ev = PolymarketEvent(
        event_id="ev-geo",
        slug="geo-election",
        title="Geopolitics 3-Way Election",
        description="Mutually exclusive outcomes",
        category=MarketCategory.GEOPOLITICS,
        neg_risk=True,
        active=True,
        closed=False,
        end_date_utc=datetime(2026, 12, 31, tzinfo=timezone.utc),
        markets=markets,
    )
    # Sum of YES asks = 0.30 + 0.35 + 0.31 = 0.96 -> 4.0% net edge (0% Geopolitics fee!)
    books = {
        "y-m1": OrderBookDTO("y-m1", asks=(OrderBookLevelDTO(Decimal("0.30"), Decimal("100")),)),
        "y-m2": OrderBookDTO("y-m2", asks=(OrderBookLevelDTO(Decimal("0.35"), Decimal("80")),)),
        "y-m3": OrderBookDTO("y-m3", asks=(OrderBookLevelDTO(Decimal("0.31"), Decimal("150")),)),
    }

    scanner = StructuralArbitrageScanner(min_edge_buffer=Decimal("0.015"), min_notional_usd=Decimal("25"))
    opp = scanner.scan_negrisk_complete_set(ev, books)
    assert opp is not None
    assert opp.arb_type == ArbType.NEGRISK_COMPLETE_SET
    assert opp.sum_ask_cost == Decimal("0.9600")
    assert opp.total_fees_per_set == Decimal("0.0000")
    assert opp.net_edge == Decimal("0.0400")
    assert opp.max_executable_sets == Decimal("80.00")


def test_negrisk_rejects_missing_leg_or_insufficient_buffer() -> None:
    markets = (
        _mk("m1", "ev-geo", "Outcome A", MarketCategory.GEOPOLITICS),
        _mk("m2", "ev-geo", "Outcome B", MarketCategory.GEOPOLITICS),
    )
    ev = PolymarketEvent(
        event_id="ev-geo",
        slug="geo",
        title="Geo Binary",
        description="Geo",
        category=MarketCategory.GEOPOLITICS,
        neg_risk=True,
        active=True,
        closed=False,
        end_date_utc=None,
        markets=markets,
    )
    scanner = StructuralArbitrageScanner(min_edge_buffer=Decimal("0.015"), min_notional_usd=Decimal("25"))

    # Missing leg m2 book -> fail-closed
    books_missing = {"y-m1": OrderBookDTO("y-m1", asks=(OrderBookLevelDTO(Decimal("0.40"), Decimal("100")),))}
    assert scanner.scan_negrisk_complete_set(ev, books_missing) is None

    # Sum = 0.99 -> net edge 0.01 < 0.015 buffer -> rejected
    books_tight = {
        "y-m1": OrderBookDTO("y-m1", asks=(OrderBookLevelDTO(Decimal("0.49"), Decimal("100")),)),
        "y-m2": OrderBookDTO("y-m2", asks=(OrderBookLevelDTO(Decimal("0.50"), Decimal("100")),)),
    }
    assert scanner.scan_negrisk_complete_set(ev, books_tight) is None


def test_term_structure_monotonicity_arbitrage_detection() -> None:
    s1 = extract_deadline_and_stem("Will a regional ceasefire be signed by March 31, 2026?")
    s2 = extract_deadline_and_stem("Will a regional ceasefire be signed by June 30, 2026?")
    assert s1 is not None and s2 is not None
    assert s1[0] == s2[0]
    assert s1[1] < s2[1]

    m_early = _mk(
        "m-mar",
        "ev-term",
        "Will a regional ceasefire be signed by March 31, 2026?",
        MarketCategory.GEOPOLITICS,
        neg_risk=False,
    )
    m_late = _mk(
        "m-jun",
        "ev-term",
        "Will a regional ceasefire be signed by June 30, 2026?",
        MarketCategory.GEOPOLITICS,
        neg_risk=False,
    )
    ev = PolymarketEvent(
        event_id="ev-term",
        slug="ceasefire-dates",
        title="Regional Ceasefire Deadline Series",
        description="Date series",
        category=MarketCategory.GEOPOLITICS,
        neg_risk=False,
        active=True,
        closed=False,
        end_date_utc=datetime(2026, 6, 30, tzinfo=timezone.utc),
        markets=(m_early, m_late),
    )

    # Inversion: earlier deadline priced higher than later deadline!
    # ask(NO_early) = 0.45 (implies YES_early ~0.55), ask(YES_late) = 0.49 -> total = 0.94 -> +6.0% guaranteed arb!
    books = {
        "n-m-mar": OrderBookDTO("n-m-mar", asks=(OrderBookLevelDTO(Decimal("0.45"), Decimal("120")),)),
        "y-m-jun": OrderBookDTO("y-m-jun", asks=(OrderBookLevelDTO(Decimal("0.49"), Decimal("90")),)),
    }
    scanner = StructuralArbitrageScanner(min_edge_buffer=Decimal("0.015"), min_notional_usd=Decimal("25"))
    opps = scanner.scan_term_structure_monotonicity([ev], books)
    assert len(opps) == 1
    opp = opps[0]
    assert opp.arb_type == ArbType.TERM_STRUCTURE_MONOTONICITY
    assert opp.sum_ask_cost == Decimal("0.9400")
    assert opp.net_edge == Decimal("0.0600")
    assert opp.max_executable_sets == Decimal("90.00")
