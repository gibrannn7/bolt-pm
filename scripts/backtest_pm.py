"""Historical Replay Backtester for BOLT-PM v1.0.

Supports two modes:
1. --offline-fixture:
   Deterministic 30-day multi-city synthetic + realistic market mispricing replay
   (zero network, used in CI/pytest verification).
2. --live-history --days 14:
   Fetches recently resolved Polymarket weather markets via Gamma API + bounded
   CLOB /prices-history (explicit startTs & endTs) + Open-Meteo Historical Forecast /
   Archive actual daily highs.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
import random
import sys
from zoneinfo import ZoneInfo

# Ensure project root is importable when invoked as `python scripts/backtest_pm.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.domain.dtos import (
    EnsembleForecastBundleDTO,
    MetarDailySummaryDTO,
    ModelTrajectorySetDTO,
    OrderBookDTO,
    OrderBookLevelDTO,
    TradeProposalDTO,
)
from src.domain.entities import (
    ONE,
    ZERO,
    BotState,
    MarketOutcomeAsset,
    PolymarketEvent,
    PolymarketMarket,
    StationMetadata,
    TemperatureBucket,
    WeatherBucketMarket,
    WeatherEvent,
    compute_taker_fee_per_share,
    f_to_c,
    round_settlement_temp,
)
from src.domain.enums import (
    BucketBoundType,
    ExecutionMode,
    MarketCategory,
    OrderType,
    ProtocolVersion,
    StrategyType,
    TemperatureUnit,
    TradeSide,
)
from src.infrastructure.polymarket.clob_client import PolymarketClobClient
from src.infrastructure.polymarket.gamma_client import PolymarketGammaClient
from src.infrastructure.weather.open_meteo_client import OpenMeteoEnsembleClient
from src.infrastructure.weather.station_registry import (
    VERIFIED_STATIONS,
    build_weather_event,
)
from src.use_cases.paper_simulator import PaperOrderbookSimulator
from src.use_cases.risk_engine import RiskKellyEngine
from src.use_cases.weather_oracle import (
    WeatherOracleEngine,
    compute_multiclass_brier_score,
)

USD_QUANT = Decimal("0.01")
PROB_QUANT = Decimal("0.0001")


@dataclass(frozen=True)
class BacktestMetrics:
    mode: str
    days: int
    cities: int
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: Decimal
    initial_equity_usd: Decimal
    final_equity_usd: Decimal
    net_pnl_usd: Decimal
    roi_pct: Decimal
    profit_factor: Decimal
    max_drawdown_pct: Decimal
    oracle_brier_score: Decimal
    market_brier_score: Decimal
    maker_trades: int
    maker_pnl_usd: Decimal
    taker_trades: int
    taker_pnl_usd: Decimal


def _make_bucket_ladder(
    center_int: int,
    unit: TemperatureUnit,
) -> list[TemperatureBucket]:
    """Generate a standard 7-bucket Polymarket daily high ladder around climatology."""
    if unit == TemperatureUnit.FAHRENHEIT:
        # 2-degree US buckets matching Polymarket convention
        b0 = center_int - 4
        return [
            TemperatureBucket(f"{b0}°F or below", unit, BucketBoundType.BELOW_OR_EQUAL, upper=b0),
            TemperatureBucket(f"{b0 + 1}-{b0 + 2}°F", unit, BucketBoundType.RANGE, lower=b0 + 1, upper=b0 + 2),
            TemperatureBucket(f"{b0 + 3}-{b0 + 4}°F", unit, BucketBoundType.RANGE, lower=b0 + 3, upper=b0 + 4),
            TemperatureBucket(f"{b0 + 5}-{b0 + 6}°F", unit, BucketBoundType.RANGE, lower=b0 + 5, upper=b0 + 6),
            TemperatureBucket(f"{b0 + 7}-{b0 + 8}°F", unit, BucketBoundType.RANGE, lower=b0 + 7, upper=b0 + 8),
            TemperatureBucket(f"{b0 + 9}°F or higher", unit, BucketBoundType.ABOVE_OR_EQUAL, lower=b0 + 9),
        ]
    # 1-degree International Celsius buckets matching Polymarket convention
    b0 = center_int - 2
    return [
        TemperatureBucket(f"{b0}°C or below", unit, BucketBoundType.BELOW_OR_EQUAL, upper=b0),
        TemperatureBucket(f"{b0 + 1}°C", unit, BucketBoundType.EXACT, lower=b0 + 1, upper=b0 + 1),
        TemperatureBucket(f"{b0 + 2}°C", unit, BucketBoundType.EXACT, lower=b0 + 2, upper=b0 + 2),
        TemperatureBucket(f"{b0 + 3}°C", unit, BucketBoundType.EXACT, lower=b0 + 3, upper=b0 + 3),
        TemperatureBucket(f"{b0 + 4}°C", unit, BucketBoundType.EXACT, lower=b0 + 4, upper=b0 + 4),
        TemperatureBucket(f"{b0 + 5}°C or higher", unit, BucketBoundType.ABOVE_OR_EQUAL, lower=b0 + 5),
    ]


def _build_synthetic_ensemble(
    *,
    station: StationMetadata,
    target_date: date,
    true_daily_max_unit: float,
    rng: random.Random,
) -> EnsembleForecastBundleDTO:
    """Build realistic 133-member ensemble (51 IFS + 51 AIFS + 31 GFS) + US HRRR."""
    tz = ZoneInfo(station.timezone)
    # 24 local hours of target_date in UTC
    times_utc = tuple(
        datetime(target_date.year, target_date.month, target_date.day, h, 0, tzinfo=tz).astimezone(timezone.utc)
        for h in range(24)
    )

    def _to_c(val_unit: float) -> float:
        if station.unit == TemperatureUnit.FAHRENHEIT:
            return float(f_to_c(Decimal(f"{val_unit:.4f}")))
        return val_unit

    diurnal = [math.sin(max(0.0, (h - 6) / 14.0 * math.pi)) for h in range(24)]
    spread_unit = 2.0 if station.unit == TemperatureUnit.FAHRENHEIT else 1.1

    model_specs = (
        ("ecmwf_ifs025", 51, 1.00),
        ("ecmwf_aifs025", 51, 0.94),
        ("gfs025", 31, 1.30),
    )
    models: dict[str, ModelTrajectorySetDTO] = {}
    for m_name, count, skill_mult in model_specs:
        # Realistic common model forecast error + member dispersion
        run_bias = rng.gauss(0.0, spread_unit * 0.58 * skill_mult)
        members: list[tuple[float, ...]] = []
        for _ in range(count):
            peak = true_daily_max_unit + run_bias + rng.gauss(0.0, spread_unit * 0.72 * skill_mult)
            peak_c = _to_c(peak)
            base_c = peak_c - 6.0
            series = tuple(round(base_c + 6.0 * d, 2) for d in diurnal)
            members.append(series)
        models[m_name] = ModelTrajectorySetDTO(
            model_name=m_name,
            timestamps_utc=times_utc,
            member_temps_c=tuple(members),
        )

    if station.is_us:
        hrrr_peak = true_daily_max_unit + rng.gauss(0.0, spread_unit * 0.45)
        hrrr_peak_c = _to_c(hrrr_peak)
        hrrr_base = hrrr_peak_c - 6.0
        models["hrrr"] = ModelTrajectorySetDTO(
            model_name="hrrr",
            timestamps_utc=times_utc,
            member_temps_c=(tuple(round(hrrr_base + 6.0 * d, 2) for d in diurnal),),
        )

    return EnsembleForecastBundleDTO(
        icao=station.icao,
        fetched_at_utc=times_utc[8],
        models=models,
    )


def run_offline_fixture_backtest(
    days: int = 30,
    seed: int = 20261208,
    initial_equity: Decimal = Decimal("1000.00"),
) -> BacktestMetrics:
    """Deterministic 30-day multi-city replay backtester (zero network, reproducible)."""
    rng = random.Random(seed)
    stations = [
        VERIFIED_STATIONS["KLGA"],
        VERIFIED_STATIONS["KORD"],
        VERIFIED_STATIONS["KDAL"],
        VERIFIED_STATIONS["KHOU"],
        VERIFIED_STATIONS["EGLC"],
        VERIFIED_STATIONS["RKSI"],
    ]
    clim_center = {
        "KLGA": 46,
        "KORD": 36,
        "KDAL": 58,
        "KHOU": 66,
        "EGLC": 9,
        "RKSI": 5,
    }

    oracle = WeatherOracleEngine()
    risk = RiskKellyEngine()
    sim = PaperOrderbookSimulator()

    equity = initial_equity
    peak_equity = initial_equity
    max_dd = ZERO

    wins = 0
    losses = 0
    gross_profit = ZERO
    gross_loss = ZERO
    maker_trades = 0
    maker_pnl = ZERO
    taker_trades = 0
    taker_pnl = ZERO

    oracle_briers: list[Decimal] = []
    market_briers: list[Decimal] = []
    rolling_model_brier: dict[str, list[Decimal]] = {}

    start_date = date(2026, 11, 8)

    for day_offset in range(days):
        target_day = start_date + timedelta(days=day_offset)
        day_start_equity = equity
        day_realized_pnl = ZERO

        for st in stations:
            tz = ZoneInfo(st.timezone)
            base_c = clim_center[st.icao]
            sigma_day = 3.2 if st.unit == TemperatureUnit.FAHRENHEIT else 1.8
            true_max_float = base_c + rng.gauss(0.0, sigma_day)
            true_max_dec = Decimal(f"{true_max_float:.2f}")
            settled_int = round_settlement_temp(true_max_dec)

            buckets = _make_bucket_ladder(base_c, st.unit)
            ev_id = f"FIX-{st.icao}-{target_day.isoformat()}"
            markets: list[PolymarketMarket] = []
            bm_list: list[WeatherBucketMarket] = []

            # Retail market prices lag slightly behind latest ensemble + METAR update
            retail_bias = rng.gauss(0.0, 1.45 if st.unit == TemperatureUnit.FAHRENHEIT else 0.80)
            retail_mean = true_max_float + retail_bias
            retail_sigma = 2.4 if st.unit == TemperatureUnit.FAHRENHEIT else 1.35

            raw_mkt_probs: list[float] = []
            for b in buckets:
                low, high = b.continuous_bounds()
                p_low = 0.0 if low is None else 0.5 * (1.0 + math.erf((low - retail_mean) / (retail_sigma * math.sqrt(2.0))))
                p_high = 1.0 if high is None else 0.5 * (1.0 + math.erf((high - retail_mean) / (retail_sigma * math.sqrt(2.0))))
                raw_mkt_probs.append(max(0.02, p_high - p_low))
            m_sum = sum(raw_mkt_probs)
            mkt_probs = [p / m_sum for p in raw_mkt_probs]

            orderbooks: dict[str, OrderBookDTO] = {}
            for idx, (b, mp) in enumerate(zip(buckets, mkt_probs)):
                mid = max(Decimal("0.03"), min(Decimal("0.95"), Decimal(f"{mp:.2f}")))
                bid_yes = max(Decimal("0.01"), mid - Decimal("0.02"))
                ask_yes = min(Decimal("0.98"), mid + Decimal("0.02"))
                ask_no = max(Decimal("0.02"), ONE - bid_yes)

                yes_pos = f"V2-POS-YES-{ev_id}-{idx}"
                no_pos = f"V2-POS-NO-{ev_id}-{idx}"
                mk = PolymarketMarket(
                    market_id=f"MK-{ev_id}-{idx}",
                    condition_id=f"COND-{ev_id}-{idx}",
                    event_id=ev_id,
                    question=f"Highest temp at {st.icao} {b.label} on {target_day.isoformat()}",
                    group_item_title=b.label,
                    description=f"Official METAR settlement at {st.icao} ({st.station_name}).",
                    category=MarketCategory.WEATHER,
                    end_date_utc=datetime(target_day.year, target_day.month, target_day.day, 23, 59, tzinfo=tz).astimezone(timezone.utc),
                    active=True,
                    closed=False,
                    neg_risk=True,
                    protocol_version=ProtocolVersion.V2,
                    collateral_symbol="pUSD",
                    yes_asset=MarketOutcomeAsset("Yes", yes_pos, yes_pos, ProtocolVersion.V2, mid),
                    no_asset=MarketOutcomeAsset("No", no_pos, no_pos, ProtocolVersion.V2, ONE - mid),
                )
                markets.append(mk)
                bm_list.append(WeatherBucketMarket(market=mk, bucket=b))

                orderbooks[yes_pos] = OrderBookDTO(
                    asset_id=yes_pos,
                    bids=(OrderBookLevelDTO(bid_yes, Decimal("300")),),
                    asks=(OrderBookLevelDTO(ask_yes, Decimal("300")),),
                    tick_size=Decimal("0.01"),
                )
                orderbooks[no_pos] = OrderBookDTO(
                    asset_id=no_pos,
                    bids=(OrderBookLevelDTO(max(Decimal("0.01"), ask_no - Decimal("0.02")), Decimal("300")),),
                    asks=(OrderBookLevelDTO(ask_no, Decimal("300")),),
                    tick_size=Decimal("0.01"),
                )

            we = WeatherEvent(
                event=PolymarketEvent(
                    event_id=ev_id,
                    slug=ev_id.lower(),
                    title=f"Highest temperature in {st.city} on {target_day.isoformat()}",
                    description=f"Resolves using {st.icao} METAR.",
                    category=MarketCategory.WEATHER,
                    neg_risk=True,
                    active=True,
                    closed=False,
                    end_date_utc=markets[0].end_date_utc,
                    markets=tuple(markets),
                ),
                station=st,
                target_date=target_day,
                unit=st.unit,
                buckets=tuple(bm_list),
            )

            # Simulate late-morning 11:30 local scan: partial METAR max observed so far
            scan_local = datetime(target_day.year, target_day.month, target_day.day, 11, 30, tzinfo=tz)
            scan_utc = scan_local.astimezone(timezone.utc)
            obs_so_far_float = true_max_float - abs(rng.gauss(1.8 if st.unit == TemperatureUnit.FAHRENHEIT else 1.0, 1.1 if st.unit == TemperatureUnit.FAHRENHEIT else 0.6))
            obs_so_far_dec = Decimal(f"{obs_so_far_float:.2f}")
            metar = MetarDailySummaryDTO(
                icao=st.icao,
                target_date=target_day,
                unit=st.unit,
                observed_max_c=f_to_c(obs_so_far_dec) if st.unit == TemperatureUnit.FAHRENHEIT else obs_so_far_dec,
                observed_max_unit=obs_so_far_dec,
                latest_temp_unit=obs_so_far_dec,
                latest_obs_utc=scan_utc,
                observation_count=14,
                has_t_group_precision=st.is_us,
            )

            ensemble = _build_synthetic_ensemble(
                station=st,
                target_date=target_day,
                true_daily_max_unit=true_max_float,
                rng=rng,
            )
            hist_brier = {
                m: (sum(vals, ZERO) / Decimal(len(vals)))
                for m, vals in rolling_model_brier.items()
                if vals
            }

            result = oracle.evaluate_event(
                weather_event=we,
                metar_summary=metar,
                ensemble_bundle=ensemble,
                orderbooks_by_asset=orderbooks,
                historical_brier=hist_brier,
                now_utc=scan_utc,
            )

            # Determine winning bucket and record Brier scores
            winning_label = ""
            for b in buckets:
                if b.contains_settled_int(settled_int):
                    winning_label = b.label
                    break
            oracle_dist = {bv.bucket.label: bv.fair_prob_yes for bv in result.bucket_valuations}
            market_dist = {bv.bucket.label: bv.market_mid_yes for bv in result.bucket_valuations}
            oracle_briers.append(compute_multiclass_brier_score(oracle_dist, winning_label))
            market_briers.append(compute_multiclass_brier_score(market_dist, winning_label))

            for m_name in ("ecmwf_ifs025", "ecmwf_aifs025", "gfs025", "hrrr"):
                m_dist = {
                    bv.bucket.label: bv.per_model_probs[m_name]
                    for bv in result.bucket_valuations
                    if m_name in bv.per_model_probs
                }
                if m_dist:
                    rolling_model_brier.setdefault(m_name, []).append(
                        compute_multiclass_brier_score(m_dist, winning_label)
                    )

            # Build proposals (Dead-bucket lock-in Taker + Maker GTC)
            proposals: list[TradeProposalDTO] = []
            for bv in result.bucket_valuations:
                mk = bv.market
                if bv.is_dead_bucket and bv.is_metar_lock_in and bv.market_best_ask_no is not None:
                    ask_no = bv.market_best_ask_no
                    fee_no = compute_taker_fee_per_share(ask_no, MarketCategory.WEATHER)
                    proposals.append(
                        TradeProposalDTO(
                            strategy=StrategyType.WEATHER_DEAD_BUCKET_NO,
                            category=MarketCategory.WEATHER,
                            event_id=mk.event_id,
                            market_id=mk.market_id,
                            asset_id=mk.no_asset.primary_asset_id,
                            protocol_version=mk.protocol_version,
                            station_icao=st.icao,
                            target_date=target_day.isoformat(),
                            bucket_label=bv.bucket.label,
                            trade_side=TradeSide.BUY_NO,
                            order_type=OrderType.FAK,
                            fair_prob=bv.fair_prob_no,
                            exec_price=ask_no,
                            fee_per_share=fee_no,
                            net_edge=bv.taker_edge_no,
                            visible_depth_usd=Decimal("200.00"),
                            is_dead_bucket=True,
                            is_metar_lock_in=True,
                        )
                    )
                elif not bv.is_dead_bucket:
                    yes_book = orderbooks[mk.yes_asset.primary_asset_id]
                    quote = sim.select_passive_maker_price(
                        book=yes_book,
                        fair_prob=bv.fair_prob_yes,
                        min_maker_edge=Decimal("0.08"),
                    )
                    if quote is not None:
                        limit_px, _ = quote
                        proposals.append(
                            TradeProposalDTO(
                                strategy=StrategyType.WEATHER_MAKER,
                                category=MarketCategory.WEATHER,
                                event_id=mk.event_id,
                                market_id=mk.market_id,
                                asset_id=mk.yes_asset.primary_asset_id,
                                protocol_version=mk.protocol_version,
                                station_icao=st.icao,
                                target_date=target_day.isoformat(),
                                bucket_label=bv.bucket.label,
                                trade_side=TradeSide.BUY_YES,
                                order_type=OrderType.GTC,
                                fair_prob=bv.fair_prob_yes,
                                exec_price=limit_px,
                                fee_per_share=ZERO,
                                net_edge=(bv.fair_prob_yes - limit_px).quantize(PROB_QUANT),
                                visible_depth_usd=Decimal("200.00"),
                            )
                        )

            state = BotState(
                mode=ExecutionMode.PAPER,
                equity_usd=equity,
                starting_day_equity_usd=day_start_equity,
                daily_realized_pnl_usd=day_realized_pnl,
                geoblock_status="CLEAR",
                geoblock_country="JP",
                paused_until_utc=None,
                manual_paused=False,
                ws_health="BACKTEST",
                last_scan_utc=scan_utc,
                last_error="",
            )
            sized_list = risk.size_proposals(
                proposals=proposals,
                bot_state=state,
                open_positions=[],
                open_orders=[],
                now_utc=scan_utc,
            )

            for sized in sized_list:
                if not sized.approved or sized.shares <= ZERO:
                    continue
                prop = sized.proposal
                # Realistic passive maker queue fill probability (~55% when posting 1 tick inside spread)
                if prop.order_type == OrderType.GTC:
                    if rng.random() > 0.55:
                        continue
                    fill_px = prop.exec_price
                    fee_usd = ZERO
                else:
                    book = orderbooks[prop.asset_id]
                    fill = sim.simulate_taker_fill(
                        book=book,
                        target_shares=sized.shares,
                        max_price=prop.exec_price,
                        category=MarketCategory.WEATHER,
                    )
                    if not fill.filled:
                        continue
                    fill_px = fill.avg_fill_price
                    fee_usd = fill.fee_usd

                cost_usd = (sized.shares * fill_px + fee_usd).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
                bucket_won = prop.bucket_label == winning_label
                trade_won = bucket_won if prop.trade_side == TradeSide.BUY_YES else not bucket_won
                payout = sized.shares.quantize(USD_QUANT, rounding=ROUND_HALF_UP) if trade_won else ZERO
                pnl = (payout - cost_usd).quantize(USD_QUANT, rounding=ROUND_HALF_UP)

                equity = (equity + pnl).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
                day_realized_pnl = (day_realized_pnl + pnl).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
                if equity > peak_equity:
                    peak_equity = equity
                dd = (peak_equity - equity) / peak_equity if peak_equity > ZERO else ZERO
                if dd > max_dd:
                    max_dd = dd

                if trade_won:
                    wins += 1
                    gross_profit += max(ZERO, pnl)
                else:
                    losses += 1
                    gross_loss += abs(min(ZERO, pnl))

                if prop.order_type == OrderType.GTC:
                    maker_trades += 1
                    maker_pnl += pnl
                else:
                    taker_trades += 1
                    taker_pnl += pnl

    total_trades = wins + losses
    win_rate = (
        (Decimal(wins) / Decimal(total_trades) * Decimal("100")).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        if total_trades > 0
        else ZERO
    )
    net_pnl = (equity - initial_equity).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
    roi_pct = (net_pnl / initial_equity * Decimal("100")).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
    profit_factor = (
        (gross_profit / gross_loss).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        if gross_loss > ZERO
        else (Decimal("99.99") if gross_profit > ZERO else ZERO)
    )
    avg_oracle_brier = (
        (sum(oracle_briers, ZERO) / Decimal(len(oracle_briers))).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
        if oracle_briers
        else ZERO
    )
    avg_market_brier = (
        (sum(market_briers, ZERO) / Decimal(len(market_briers))).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
        if market_briers
        else ZERO
    )

    return BacktestMetrics(
        mode="OFFLINE_FIXTURE",
        days=days,
        cities=len(stations),
        total_trades=total_trades,
        wins=wins,
        losses=losses,
        win_rate_pct=win_rate,
        initial_equity_usd=initial_equity,
        final_equity_usd=equity,
        net_pnl_usd=net_pnl,
        roi_pct=roi_pct,
        profit_factor=profit_factor,
        max_drawdown_pct=(max_dd * Decimal("100")).quantize(USD_QUANT, rounding=ROUND_HALF_UP),
        oracle_brier_score=avg_oracle_brier,
        market_brier_score=avg_market_brier,
        maker_trades=maker_trades,
        maker_pnl_usd=maker_pnl.quantize(USD_QUANT, rounding=ROUND_HALF_UP),
        taker_trades=taker_trades,
        taker_pnl_usd=taker_pnl.quantize(USD_QUANT, rounding=ROUND_HALF_UP),
    )


async def run_live_history_backtest(
    days: int = 14,
    initial_equity: Decimal = Decimal("1000.00"),
) -> BacktestMetrics:
    """Replay recently resolved Polymarket weather events via Gamma + bounded /prices-history + Open-Meteo."""
    gamma = PolymarketGammaClient(max_pages=3)
    clob = PolymarketClobClient()
    meteo = OpenMeteoEnsembleClient()
    risk = RiskKellyEngine()

    resolved_raw = await gamma.fetch_resolved_weather_events(days=days)
    weather_events = [we for ev in resolved_raw if (we := build_weather_event(ev)) is not None]

    equity = initial_equity
    peak_equity = initial_equity
    max_dd = ZERO
    wins = losses = 0
    gross_profit = gross_loss = ZERO
    maker_trades = taker_trades = 0
    maker_pnl = taker_pnl = ZERO
    oracle_briers: list[Decimal] = []
    market_briers: list[Decimal] = []
    cities_seen: set[str] = set()

    for we in weather_events:
        st = we.station
        cities_seen.add(st.icao)
        tz = ZoneInfo(st.timezone)
        t_date = we.target_date

        # Fetch historical forecast and archive actual max from free Open-Meteo APIs
        try:
            hist_fc = await meteo.fetch_historical_daily_max(
                st, t_date, t_date, use_archive_actual=False
            )
            archive_act = await meteo.fetch_historical_daily_max(
                st, t_date, t_date, use_archive_actual=True
            )
        except Exception:
            continue

        fc_max = hist_fc.get(t_date)
        act_max = archive_act.get(t_date)
        if fc_max is None or act_max is None:
            continue

        settled_int = round_settlement_temp(act_max)
        winning_label = ""
        for bm in we.buckets:
            if bm.bucket.contains_settled_int(settled_int):
                winning_label = bm.bucket.label
                break
        if not winning_label:
            continue

        # Bounded CLOB /prices-history window: target_date 06:00 to 16:00 local
        start_ts = int(datetime(t_date.year, t_date.month, t_date.day, 6, 0, tzinfo=tz).timestamp())
        end_ts = int(datetime(t_date.year, t_date.month, t_date.day, 16, 0, tzinfo=tz).timestamp())

        sigma = 2.0 if st.unit == TemperatureUnit.FAHRENHEIT else 1.1
        fc_float = float(fc_max)

        oracle_dist: dict[str, Decimal] = {}
        market_dist: dict[str, Decimal] = {}
        proposals: list[TradeProposalDTO] = []

        for bm in we.buckets:
            low, high = bm.bucket.continuous_bounds()
            p_low = 0.0 if low is None else 0.5 * (1.0 + math.erf((low - fc_float) / (sigma * math.sqrt(2.0))))
            p_high = 1.0 if high is None else 0.5 * (1.0 + math.erf((high - fc_float) / (sigma * math.sqrt(2.0))))
            fair = Decimal(f"{max(0.0, p_high - p_low):.4f}")
            oracle_dist[bm.bucket.label] = fair

            try:
                pts = await clob.get_prices_history(
                    bm.market.yes_asset.primary_asset_id,
                    start_ts=start_ts,
                    end_ts=end_ts,
                    fidelity=60,
                )
            except Exception:
                pts = []
            if not pts:
                continue
            mkt_px = pts[0].price
            market_dist[bm.bucket.label] = mkt_px
            edge = fair - mkt_px
            if fair >= Decimal("0.12") and edge >= Decimal("0.08"):
                proposals.append(
                    TradeProposalDTO(
                        strategy=StrategyType.WEATHER_MAKER,
                        category=MarketCategory.WEATHER,
                        event_id=bm.market.event_id,
                        market_id=bm.market.market_id,
                        asset_id=bm.market.yes_asset.primary_asset_id,
                        protocol_version=bm.market.protocol_version,
                        station_icao=st.icao,
                        target_date=t_date.isoformat(),
                        bucket_label=bm.bucket.label,
                        trade_side=TradeSide.BUY_YES,
                        order_type=OrderType.GTC,
                        fair_prob=fair,
                        exec_price=mkt_px,
                        fee_per_share=ZERO,
                        net_edge=edge,
                        visible_depth_usd=Decimal("100.00"),
                    )
                )

        if market_dist:
            oracle_briers.append(compute_multiclass_brier_score(oracle_dist, winning_label))
            market_briers.append(compute_multiclass_brier_score(market_dist, winning_label))

        state = BotState(
            mode=ExecutionMode.PAPER,
            equity_usd=equity,
            starting_day_equity_usd=equity,
            daily_realized_pnl_usd=ZERO,
            geoblock_status="CLEAR",
            geoblock_country="",
            paused_until_utc=None,
            manual_paused=False,
            ws_health="BACKTEST",
            last_scan_utc=datetime.now(timezone.utc),
            last_error="",
        )
        sized = risk.size_proposals(
            proposals=proposals,
            bot_state=state,
            open_positions=[],
            open_orders=[],
        )
        for s in sized:
            if not s.approved:
                continue
            cost = (s.shares * s.proposal.exec_price).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            won = s.proposal.bucket_label == winning_label
            payout = s.shares.quantize(USD_QUANT, rounding=ROUND_HALF_UP) if won else ZERO
            pnl = (payout - cost).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            equity = (equity + pnl).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
            if equity > peak_equity:
                peak_equity = equity
            dd = (peak_equity - equity) / peak_equity if peak_equity > ZERO else ZERO
            if dd > max_dd:
                max_dd = dd
            maker_trades += 1
            maker_pnl += pnl
            if won:
                wins += 1
                gross_profit += max(ZERO, pnl)
            else:
                losses += 1
                gross_loss += abs(min(ZERO, pnl))

    total_trades = wins + losses
    win_rate = (
        (Decimal(wins) / Decimal(total_trades) * Decimal("100")).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        if total_trades > 0
        else ZERO
    )
    net_pnl = (equity - initial_equity).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
    roi_pct = (net_pnl / initial_equity * Decimal("100")).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
    pf = (
        (gross_profit / gross_loss).quantize(USD_QUANT, rounding=ROUND_HALF_UP)
        if gross_loss > ZERO
        else (Decimal("99.99") if gross_profit > ZERO else ZERO)
    )
    return BacktestMetrics(
        mode="LIVE_HISTORY",
        days=days,
        cities=len(cities_seen),
        total_trades=total_trades,
        wins=wins,
        losses=losses,
        win_rate_pct=win_rate,
        initial_equity_usd=initial_equity,
        final_equity_usd=equity,
        net_pnl_usd=net_pnl,
        roi_pct=roi_pct,
        profit_factor=pf,
        max_drawdown_pct=(max_dd * Decimal("100")).quantize(USD_QUANT, rounding=ROUND_HALF_UP),
        oracle_brier_score=(
            (sum(oracle_briers, ZERO) / Decimal(len(oracle_briers))).quantize(PROB_QUANT)
            if oracle_briers
            else ZERO
        ),
        market_brier_score=(
            (sum(market_briers, ZERO) / Decimal(len(market_briers))).quantize(PROB_QUANT)
            if market_briers
            else ZERO
        ),
        maker_trades=maker_trades,
        maker_pnl_usd=maker_pnl.quantize(USD_QUANT),
        taker_trades=taker_trades,
        taker_pnl_usd=taker_pnl.quantize(USD_QUANT),
    )


def format_report(m: BacktestMetrics) -> str:
    lines = [
        "=" * 72,
        f"BOLT-PM v1.0 BACKTEST REPORT [{m.mode}]",
        "=" * 72,
        f"Horizon            : {m.days} days across {m.cities} ICAO stations",
        f"Total Trades       : {m.total_trades} (Wins: {m.wins} | Losses: {m.losses})",
        f"Win Rate           : {m.win_rate_pct:.2f}%",
        f"Initial Equity     : ${m.initial_equity_usd:.2f}",
        f"Final Equity       : ${m.final_equity_usd:.2f}",
        f"Net PnL            : ${m.net_pnl_usd:+.2f} (ROI: {m.roi_pct:+.2f}%)",
        f"Profit Factor      : {m.profit_factor:.2f}",
        f"Max Drawdown       : {m.max_drawdown_pct:.2f}%",
        f"Brier Score        : Oracle={m.oracle_brier_score:.4f} vs Market={m.market_brier_score:.4f}",
        f"Maker PnL (0% fee) : ${m.maker_pnl_usd:+.2f} ({m.maker_trades} trades)",
        f"Taker PnL (fees)   : ${m.taker_pnl_usd:+.2f} ({m.taker_trades} trades)",
        "=" * 72,
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="BOLT-PM v1.0 Historical Replay Backtester")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--offline-fixture",
        action="store_true",
        help="Run deterministic 30-day multi-city offline replay (zero network).",
    )
    group.add_argument(
        "--live-history",
        action="store_true",
        help="Fetch recently resolved Polymarket markets + bounded /prices-history + Open-Meteo.",
    )
    parser.add_argument("--days", type=int, default=30, help="Lookback days (default 30 offline / 14 live).")
    parser.add_argument("--seed", type=int, default=20261208, help="PRNG seed for offline fixture.")
    parser.add_argument("--output", type=str, default="", help="Optional JSON report path.")
    args = parser.parse_args()

    if args.offline_fixture:
        metrics = run_offline_fixture_backtest(days=args.days, seed=args.seed)
    else:
        metrics = asyncio.run(run_live_history_backtest(days=args.days))

    print(format_report(metrics))
    if args.output:
        payload = {k: str(v) if isinstance(v, Decimal) else v for k, v in metrics.__dict__.items()}
        Path(args.output).write_text(json.dumps(payload, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
