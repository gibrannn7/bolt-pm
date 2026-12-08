"""Unit tests for Risk Engine, Fractional Kelly Cluster Sizing & Drawdown Kill-Switch."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from src.domain.dtos import TradeProposalDTO
from src.domain.entities import ZERO, BotState, Position
from src.domain.enums import (
    ExecutionMode,
    MarketCategory,
    OrderType,
    PositionStatus,
    ProtocolVersion,
    StrategyType,
    TradeSide,
)
from src.use_cases.risk_engine import RiskKellyEngine, compute_binary_kelly_fraction


def _base_state(equity: str = "1000.00", daily_pnl: str = "0.00") -> BotState:
    return BotState(
        mode=ExecutionMode.PAPER,
        equity_usd=Decimal(equity),
        starting_day_equity_usd=Decimal("1000.00"),
        daily_realized_pnl_usd=Decimal(daily_pnl),
        geoblock_status="CLEAR",
        geoblock_country="JP",
        paused_until_utc=None,
        manual_paused=False,
        ws_health="POLLING_OK",
        last_scan_utc=datetime.now(timezone.utc),
        last_error="",
    )


def _proposal(
    *,
    event_id: str = "ev-klga",
    market_id: str = "mk-1",
    fair: str = "0.60",
    price: str = "0.40",
    fee: str = "0.00",
    order_type: OrderType = OrderType.GTC,
    depth: str = "150.00",
    is_dead: bool = False,
) -> TradeProposalDTO:
    p = Decimal(fair)
    c = Decimal(price)
    f = Decimal(fee)
    return TradeProposalDTO(
        strategy=StrategyType.WEATHER_MAKER if order_type == OrderType.GTC else StrategyType.WEATHER_DEAD_BUCKET_NO,
        category=MarketCategory.WEATHER,
        event_id=event_id,
        market_id=market_id,
        asset_id=f"asset-{market_id}",
        protocol_version=ProtocolVersion.V2,
        station_icao="KLGA",
        target_date="2026-12-08",
        bucket_label=market_id,
        trade_side=TradeSide.BUY_NO if is_dead else TradeSide.BUY_YES,
        order_type=order_type,
        fair_prob=p,
        exec_price=c,
        fee_per_share=f,
        net_edge=p - c - f,
        visible_depth_usd=Decimal(depth),
        is_dead_bucket=is_dead,
        is_metar_lock_in=is_dead,
    )


def test_binary_kelly_formula_exact() -> None:
    # p = 0.60, c = 0.40 -> f* = (0.60 - 0.40) / (1 - 0.40) = 0.20 / 0.60 = 0.3333
    assert compute_binary_kelly_fraction(Decimal("0.60"), Decimal("0.40")) == Decimal("0.3333")
    assert compute_binary_kelly_fraction(Decimal("0.35"), Decimal("0.40")) == ZERO


def test_edge_gates_and_min_depth_and_dead_bucket_exception() -> None:
    risk = RiskKellyEngine()
    state = _base_state()

    # Edge 0.05 < 0.08 maker gate -> rejected
    r_low_edge = risk.size_proposals(
        proposals=[_proposal(fair="0.45", price="0.40")],
        bot_state=state,
        open_positions=[],
        open_orders=[],
    )[0]
    assert r_low_edge.approved is False

    # Model prob 0.10 < 0.12 -> rejected even if edge >= 0.08
    r_lottery = risk.size_proposals(
        proposals=[_proposal(fair="0.10", price="0.01")],
        bot_state=state,
        open_positions=[],
        open_orders=[],
    )[0]
    assert r_lottery.approved is False

    # Depth $15 < $25 -> rejected
    r_thin = risk.size_proposals(
        proposals=[_proposal(fair="0.60", price="0.40", depth="15.00")],
        bot_state=state,
        open_positions=[],
        open_orders=[],
    )[0]
    assert r_thin.approved is False

    # Dead-bucket BUY NO with P_no=0.99, ask_no=0.88 passes lock-in rule
    r_dead = risk.size_proposals(
        proposals=[
            _proposal(
                fair="0.99",
                price="0.88",
                fee="0.001",
                order_type=OrderType.FAK,
                is_dead=True,
            )
        ],
        bot_state=state,
        open_positions=[],
        open_orders=[],
    )[0]
    assert r_dead.approved is True
    assert r_dead.stake_usd <= Decimal("30.00")  # <= 3.0% single bucket cap


def test_single_bucket_3pct_cluster_7pct_and_portfolio_45pct_caps() -> None:
    risk = RiskKellyEngine()
    state = _base_state(equity="1000.00")

    # 3 strong adjacent buckets in the same event:
    # Single bucket cap = $30 each, but event cluster cap = $70 total across the 3!
    props = [
        _proposal(event_id="ev-klga", market_id="mk-1", fair="0.65", price="0.35"),
        _proposal(event_id="ev-klga", market_id="mk-2", fair="0.55", price="0.30"),
        _proposal(event_id="ev-klga", market_id="mk-3", fair="0.50", price="0.28"),
    ]
    sized = risk.size_proposals(
        proposals=props,
        bot_state=state,
        open_positions=[],
        open_orders=[],
    )
    total_cluster = sum((s.stake_usd for s in sized if s.approved), ZERO)
    for s in sized:
        assert s.stake_usd <= Decimal("30.00")
    assert total_cluster <= Decimal("70.00")
    assert total_cluster >= Decimal("65.00")  # Filled up to ~7% cluster cap

    # Portfolio cap check: already holding $440 exposure (44% of $1000) -> only $10 remaining (< 45%)
    existing_pos = Position(
        position_id="p-existing",
        mode=ExecutionMode.PAPER,
        strategy=StrategyType.WEATHER_MAKER,
        event_id="ev-other",
        market_id="mk-other",
        asset_id="a-other",
        station_icao="EGLC",
        target_date="2026-12-08",
        bucket_label="10°C",
        trade_side=TradeSide.BUY_YES,
        shares=Decimal("1000"),
        avg_entry_price=Decimal("0.44"),
        total_cost_usd=Decimal("440.00"),
        status=PositionStatus.OPEN,
    )
    sized_port = risk.size_proposals(
        proposals=[_proposal(event_id="ev-klga", market_id="mk-1", fair="0.65", price="0.35")],
        bot_state=state,
        open_positions=[existing_pos],
        open_orders=[],
    )[0]
    assert sized_port.approved is True
    assert sized_port.stake_usd <= Decimal("10.00")


def test_daily_drawdown_8pct_kill_switch_pauses_for_12_hours() -> None:
    risk = RiskKellyEngine()
    now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    dd_state = _base_state(equity="920.00", daily_pnl="-80.00")

    halted, pause_until, reason = risk.check_drawdown_kill_switch(dd_state, now_utc=now)
    assert halted is True
    assert pause_until == now + timedelta(hours=12)
    assert "kill-switch" in reason.lower()

    res = risk.size_proposals(
        proposals=[_proposal(fair="0.70", price="0.30")],
        bot_state=dd_state,
        open_positions=[],
        open_orders=[],
        now_utc=now,
    )[0]
    assert res.approved is False
