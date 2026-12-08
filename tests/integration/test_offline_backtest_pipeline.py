"""Integration test for deterministic 30-day offline replay backtester."""

from __future__ import annotations

from decimal import Decimal

from scripts.backtest_pm import format_report, run_offline_fixture_backtest


def test_offline_fixture_backtest_deterministic_and_beats_market_brier() -> None:
    m1 = run_offline_fixture_backtest(days=30, seed=20261208)
    m2 = run_offline_fixture_backtest(days=30, seed=20261208)

    assert m1 == m2
    assert m1.mode == "OFFLINE_FIXTURE"
    assert m1.days == 30
    assert m1.cities == 6
    assert m1.total_trades > 0
    assert m1.oracle_brier_score < m1.market_brier_score
    assert m1.final_equity_usd > Decimal("0")

    report = format_report(m1)
    assert "BOLT-PM v1.0 BACKTEST REPORT" in report
    assert "Brier Score" in report
