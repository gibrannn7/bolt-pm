"""Shared pytest fixtures for BOLT-PM unit and integration tests."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import pytest

from src.domain.entities import (
    MarketOutcomeAsset,
    PolymarketEvent,
    PolymarketMarket,
)
from src.domain.enums import MarketCategory, ProtocolVersion


@pytest.fixture
def sample_klga_event() -> PolymarketEvent:
    """Realistic Polymarket KLGA daily high event with 6 buckets (Protocol V2)."""
    labels = [
        "48°F or below",
        "49-50°F",
        "51-52°F",
        "53-54°F",
        "55-56°F",
        "57°F or higher",
    ]
    prices = ["0.08", "0.18", "0.30", "0.24", "0.14", "0.06"]
    desc = (
        "This market will resolve to the highest temperature recorded at "
        "LaGuardia Airport (KLGA) on December 8, 2026 in degrees Fahrenheit, "
        "using routine METAR observations from aviationweather.gov."
    )
    end_dt = datetime(2026, 12, 9, 4, 59, tzinfo=timezone.utc)
    markets = []
    for idx, (lbl, px) in enumerate(zip(labels, prices)):
        p_yes = Decimal(px)
        p_no = Decimal("1") - p_yes
        mk = PolymarketMarket(
            market_id=f"mk-klga-{idx}",
            condition_id=f"cond-klga-{idx}",
            event_id="ev-klga-2026-12-08",
            question=f"Will the highest temperature in New York City be {lbl} on December 8, 2026?",
            group_item_title=lbl,
            description=desc,
            category=MarketCategory.WEATHER,
            end_date_utc=end_dt,
            active=True,
            closed=False,
            neg_risk=True,
            protocol_version=ProtocolVersion.V2,
            collateral_symbol="pUSD",
            yes_asset=MarketOutcomeAsset(
                outcome="Yes",
                token_id=f"tok-y-{idx}",
                position_id=f"pos-y-{idx}",
                protocol_version=ProtocolVersion.V2,
                last_price=p_yes,
            ),
            no_asset=MarketOutcomeAsset(
                outcome="No",
                token_id=f"tok-n-{idx}",
                position_id=f"pos-n-{idx}",
                protocol_version=ProtocolVersion.V2,
                last_price=p_no,
            ),
        )
        markets.append(mk)

    return PolymarketEvent(
        event_id="ev-klga-2026-12-08",
        slug="highest-temperature-in-nyc-on-december-8-2026",
        title="Highest temperature in NYC on December 8, 2026?",
        description=desc,
        category=MarketCategory.WEATHER,
        neg_risk=True,
        active=True,
        closed=False,
        end_date_utc=end_dt,
        markets=tuple(markets),
        tags=("weather", "temperature"),
    )
