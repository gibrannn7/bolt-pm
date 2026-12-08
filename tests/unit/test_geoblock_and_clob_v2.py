"""Unit tests for Geoblock Fail-Closed Guard, Gamma V1/V2 Parsing & Bounded CLOB History."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import pytest

from src.domain.dtos import GeoblockStatusDTO
from src.domain.enums import ExecutionMode, GeoblockState, OrderType, ProtocolVersion
from src.domain.interfaces import IGeoblockClient
from src.infrastructure.polymarket.clob_client import (
    GeoblockBlockedError,
    PolymarketClobClient,
    build_live_order_payload,
)
from src.infrastructure.polymarket.gamma_client import parse_gamma_event


class _StubGeoblock(IGeoblockClient):
    def __init__(self, status: GeoblockStatusDTO) -> None:
        self._status = status

    async def check(self) -> GeoblockStatusDTO:
        return self._status


class _FakeSdk:
    def __init__(self) -> None:
        self.posted: list[dict] = []

    def create_and_post_order(self, *, order_args, options, order_type):
        self.posted.append({"order_args": order_args, "options": options, "order_type": order_type})
        return {"orderID": "LIVE-999"}


def test_gamma_stringified_json_and_protocol_v2_vs_v1_detection() -> None:
    raw_v2 = {
        "id": "ev-v2",
        "slug": "highest-temperature-nyc-dec-8",
        "title": "Highest temperature in NYC on December 8, 2026",
        "description": "LaGuardia Airport (KLGA) in °F",
        "negRisk": True,
        "active": True,
        "closed": False,
        "tags": [{"slug": "weather"}],
        "markets": [
            {
                "id": "mk-v2",
                "conditionId": "0xcondv2",
                "question": "53-54°F?",
                "groupItemTitle": "53-54°F",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.42", "0.58"]',
                "clobTokenIds": '["111", "222"]',
                "positionIds": '["9990001", "9990002"]',
                "protocolVersion": "2",
                "collateralSymbol": "pUSD",
                "active": True,
                "closed": False,
            }
        ],
    }
    ev_v2 = parse_gamma_event(raw_v2)
    assert len(ev_v2.markets) == 1
    mk_v2 = ev_v2.markets[0]
    assert mk_v2.protocol_version == ProtocolVersion.V2
    assert mk_v2.collateral_symbol == "pUSD"
    assert mk_v2.yes_asset.primary_asset_id == "9990001"
    assert mk_v2.yes_asset.last_price == Decimal("0.42")

    # Legacy V1 market (no positionIds -> token_id + USDC)
    raw_v1 = {
        **raw_v2,
        "id": "ev-v1",
        "markets": [
            {
                "id": "mk-v1",
                "conditionId": "0xcondv1",
                "question": "Legacy?",
                "outcomes": '["Yes", "No"]',
                "outcomePrices": '["0.50", "0.50"]',
                "clobTokenIds": '["555", "666"]',
                "active": True,
                "closed": False,
            }
        ],
    }
    ev_v1 = parse_gamma_event(raw_v1)
    mk_v1 = ev_v1.markets[0]
    assert mk_v1.protocol_version == ProtocolVersion.V1
    assert mk_v1.collateral_symbol == "USDC"
    assert mk_v1.yes_asset.primary_asset_id == "555"


def test_mutually_exclusive_v2_position_id_vs_v1_token_id_order_payload() -> None:
    p_v2 = build_live_order_payload(
        asset_id="9990001",
        protocol_version=ProtocolVersion.V2,
        price=Decimal("0.42"),
        shares=Decimal("50"),
        order_type=OrderType.GTC,
        tick_size=Decimal("0.01"),
    )
    assert p_v2["exchange"] == "ExchangeV3"
    assert p_v2["collateral"] == "pUSD"
    assert p_v2["eip712_domain_version"] == "3"
    assert "position_id" in p_v2["order_args"]
    assert "token_id" not in p_v2["order_args"]

    p_v1 = build_live_order_payload(
        asset_id="555",
        protocol_version=ProtocolVersion.V1,
        price=Decimal("0.42"),
        shares=Decimal("50"),
        order_type=OrderType.GTC,
        tick_size=Decimal("0.01"),
    )
    assert p_v1["exchange"] == "CTFExchange"
    assert p_v1["collateral"] == "USDC"
    assert "token_id" in p_v1["order_args"]
    assert "position_id" not in p_v1["order_args"]


@pytest.mark.asyncio
async def test_geoblock_fail_closed_in_live_mode_and_allowed_when_clear() -> None:
    blocked_geo = _StubGeoblock(
        GeoblockStatusDTO(
            state=GeoblockState.BLOCKED,
            blocked=True,
            country="US",
            checked_at=datetime.now(timezone.utc),
        )
    )
    fake_sdk = _FakeSdk()
    clob_blocked = PolymarketClobClient(
        mode=ExecutionMode.LIVE,
        geoblock_client=blocked_geo,
        sdk_client=fake_sdk,
    )
    with pytest.raises(GeoblockBlockedError):
        await clob_blocked.post_live_order(
            asset_id="9990001",
            protocol_version=ProtocolVersion.V2,
            price=Decimal("0.40"),
            shares=Decimal("25"),
            order_type=OrderType.GTC,
            tick_size=Decimal("0.01"),
        )
    assert len(fake_sdk.posted) == 0

    # Unreachable geoblock also fails closed in LIVE mode
    unreachable_geo = _StubGeoblock(
        GeoblockStatusDTO(
            state=GeoblockState.UNREACHABLE,
            blocked=True,
            error="timeout",
            checked_at=datetime.now(timezone.utc),
        )
    )
    clob_unreach = PolymarketClobClient(
        mode=ExecutionMode.LIVE,
        geoblock_client=unreachable_geo,
        sdk_client=fake_sdk,
    )
    with pytest.raises(GeoblockBlockedError):
        await clob_unreach.assert_geoblock_clear_for_live()

    # Clear geoblock (e.g., Tokyo JP VPS) routes V2 order cleanly
    clear_geo = _StubGeoblock(
        GeoblockStatusDTO(
            state=GeoblockState.CLEAR,
            blocked=False,
            country="JP",
            checked_at=datetime.now(timezone.utc),
        )
    )
    clob_clear = PolymarketClobClient(
        mode=ExecutionMode.LIVE,
        geoblock_client=clear_geo,
        sdk_client=fake_sdk,
    )
    resp = await clob_clear.post_live_order(
        asset_id="9990001",
        protocol_version=ProtocolVersion.V2,
        price=Decimal("0.40"),
        shares=Decimal("25"),
        order_type=OrderType.GTC,
        tick_size=Decimal("0.01"),
    )
    assert resp["orderID"] == "LIVE-999"
    assert fake_sdk.posted[0]["order_args"]["position_id"] == "9990001"
    assert "token_id" not in fake_sdk.posted[0]["order_args"]


@pytest.mark.asyncio
async def test_prices_history_rejects_unbounded_windows() -> None:
    clob = PolymarketClobClient()
    with pytest.raises(ValueError):
        await clob.get_prices_history("111", start_ts=1000, end_ts=1000)
    with pytest.raises(ValueError):
        # 60-day window exceeds strict 30-day bounded cap
        await clob.get_prices_history("111", start_ts=1_700_000_000, end_ts=1_700_000_000 + 60 * 86400)
