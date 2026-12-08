"""Live Read-Only Dry Scan for BOLT-PM v1.0.

Queries live public endpoints (Polymarket Geoblock, Gamma, CLOB, aviationweather.gov METAR,
and Open-Meteo 133-member Ensemble + US HRRR) with ZERO orders placed and ZERO DB mutations.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.config.settings import get_settings
from src.domain.entities import (
    MarketOutcomeAsset,
    PolymarketEvent,
    PolymarketMarket,
    TemperatureBucket,
    WeatherBucketMarket,
    WeatherEvent,
)
from src.domain.enums import (
    BucketBoundType,
    MarketCategory,
    ProtocolVersion,
    TemperatureUnit,
)
from src.infrastructure.polymarket.clob_client import PolymarketClobClient
from src.infrastructure.polymarket.gamma_client import PolymarketGammaClient
from src.infrastructure.polymarket.geoblock import PolymarketGeoblockClient
from src.infrastructure.weather.metar_client import AviationWeatherMetarClient
from src.infrastructure.weather.open_meteo_client import OpenMeteoEnsembleClient
from src.infrastructure.weather.station_registry import (
    VERIFIED_STATIONS,
    build_weather_event,
)
from src.use_cases.structural_arb import StructuralArbitrageScanner
from src.use_cases.weather_oracle import WeatherOracleEngine


def _build_diagnostic_ladder_event(icao: str, center: int) -> WeatherEvent:
    """Construct a read-only diagnostic bucket ladder when Polymarket Gamma is blocked on local network."""
    st = VERIFIED_STATIONS[icao]
    now_local = datetime.now(ZoneInfo(st.timezone))
    t_date = now_local.date()
    unit = st.unit
    if unit == TemperatureUnit.FAHRENHEIT:
        buckets = [
            TemperatureBucket(f"{center - 4}°F or below", unit, BucketBoundType.BELOW_OR_EQUAL, upper=center - 4),
            TemperatureBucket(f"{center - 3}-{center - 2}°F", unit, BucketBoundType.RANGE, lower=center - 3, upper=center - 2),
            TemperatureBucket(f"{center - 1}-{center}°F", unit, BucketBoundType.RANGE, lower=center - 1, upper=center),
            TemperatureBucket(f"{center + 1}-{center + 2}°F", unit, BucketBoundType.RANGE, lower=center + 1, upper=center + 2),
            TemperatureBucket(f"{center + 3}°F or higher", unit, BucketBoundType.ABOVE_OR_EQUAL, lower=center + 3),
        ]
    else:
        buckets = [
            TemperatureBucket(f"{center - 2}°C or below", unit, BucketBoundType.BELOW_OR_EQUAL, upper=center - 2),
            TemperatureBucket(f"{center - 1}°C", unit, BucketBoundType.EXACT, lower=center - 1, upper=center - 1),
            TemperatureBucket(f"{center}°C", unit, BucketBoundType.EXACT, lower=center, upper=center),
            TemperatureBucket(f"{center + 1}°C", unit, BucketBoundType.EXACT, lower=center + 1, upper=center + 1),
            TemperatureBucket(f"{center + 2}°C or higher", unit, BucketBoundType.ABOVE_OR_EQUAL, lower=center + 2),
        ]

    markets = []
    bms = []
    for idx, b in enumerate(buckets):
        mk = PolymarketMarket(
            market_id=f"DIAG-{icao}-{idx}",
            condition_id=f"DIAG-COND-{icao}-{idx}",
            event_id=f"DIAG-{icao}",
            question=f"Highest temperature in {st.city} ({b.label}) on {t_date.isoformat()}",
            group_item_title=b.label,
            description=f"Diagnostic read-only ladder for {st.icao} ({st.station_name}).",
            category=MarketCategory.WEATHER,
            end_date_utc=datetime.now(timezone.utc),
            active=True,
            closed=False,
            neg_risk=True,
            protocol_version=ProtocolVersion.V2,
            collateral_symbol="pUSD",
            yes_asset=MarketOutcomeAsset("Yes", f"DIAG-Y-{icao}-{idx}", f"DIAG-Y-{icao}-{idx}", ProtocolVersion.V2, Decimal("0.20")),
            no_asset=MarketOutcomeAsset("No", f"DIAG-N-{icao}-{idx}", f"DIAG-N-{icao}-{idx}", ProtocolVersion.V2, Decimal("0.80")),
        )
        markets.append(mk)
        bms.append(WeatherBucketMarket(market=mk, bucket=b))

    return WeatherEvent(
        event=PolymarketEvent(
            event_id=f"DIAG-{icao}",
            slug=f"diag-{icao.lower()}",
            title=f"Diagnostic Ladder - {st.city} ({icao})",
            description=f"Station {st.icao}",
            category=MarketCategory.WEATHER,
            neg_risk=True,
            active=True,
            closed=False,
            end_date_utc=datetime.now(timezone.utc),
            markets=tuple(markets),
        ),
        station=st,
        target_date=t_date,
        unit=unit,
        buckets=tuple(bms),
    )


async def run_dry_scan() -> None:
    settings = get_settings()
    geoblock = PolymarketGeoblockClient(url=settings.geoblock_api_url, timeout_sec=8.0)
    gamma = PolymarketGammaClient(
        base_url=settings.gamma_api_base_url,
        timeout_sec=8.0,
        max_pages=2,
        page_delay_sec=0.2,
    )
    clob = PolymarketClobClient(base_url=settings.clob_api_base_url, timeout_sec=8.0)
    metar_client = AviationWeatherMetarClient(api_url=settings.metar_api_url, timeout_sec=15.0)
    ensemble_client = OpenMeteoEnsembleClient(
        ensemble_url=settings.open_meteo_ensemble_url,
        forecast_url=settings.open_meteo_forecast_url,
        timeout_sec=20.0,
    )
    oracle = WeatherOracleEngine()
    arb_scanner = StructuralArbitrageScanner()

    print("=" * 88)
    print("BOLT-PM v1.0 LIVE READ-ONLY DRY SCAN (ZERO ORDERS / ZERO DB WRITES)")
    print("=" * 88)

    # 1. Geoblock
    geo = await geoblock.check()
    print(
        f"[1/4] POLYMARKET GEOBLOCK : state={geo.state.value} blocked={geo.blocked} "
        f"country={geo.country or 'N/A'} error={geo.error or 'NONE'}"
    )

    # 2. Gamma Market Discovery
    gamma_weather_raw = await gamma.fetch_active_weather_events()
    gamma_arb_raw = await gamma.fetch_active_arb_events()
    verified_weather_events = [
        we for ev in gamma_weather_raw if (we := build_weather_event(ev)) is not None
    ]
    print(
        f"[2/4] GAMMA DISCOVERY     : raw_weather={len(gamma_weather_raw)} "
        f"verified_weather={len(verified_weather_events)} arb_events={len(gamma_arb_raw)}"
    )

    # If Polymarket Gamma is unreachable from this local ISP, run live METAR + 133-member Ensemble
    # across 6 core Polymarket stations to prove real atmospheric pipeline end-to-end.
    diagnostic_fallback = False
    if not verified_weather_events:
        diagnostic_fallback = True
        print(
            "      NOTE: Gamma returned 0 active weather events (Polymarket API unreachable from this host). "
            "Executing live aviationweather.gov METAR + live Open-Meteo 133-member Ensemble + US HRRR verification."
        )
        diagnostic_stations = ["KLGA", "KORD", "KDAL", "KHOU", "EGLC", "RKSI"]
        stations = [VERIFIED_STATIONS[code] for code in diagnostic_stations]
        dates_by_icao = {
            st.icao: datetime.now(ZoneInfo(st.timezone)).date() for st in stations
        }
    else:
        stations = list({we.station.icao: we.station for we in verified_weather_events}.values())
        dates_by_icao = {we.station.icao: we.target_date for we in verified_weather_events}

    # 3. Live METAR + Live 133-Member Open-Meteo Ensemble + US HRRR
    metar_map = await metar_client.fetch_daily_summaries(
        stations=stations,
        target_dates_by_icao=dates_by_icao,
        hours=24,
    )
    ensemble_map = await ensemble_client.fetch_ensembles(
        stations=stations,
        include_hrrr_for_us=True,
        forecast_days=2,
    )

    metar_ok = sum(1 for s in metar_map.values() if s.observation_count > 0)
    total_members_sample = next(
        (b.total_ensemble_members for b in ensemble_map.values()), 0
    )
    hrrr_stations = [icao for icao, b in ensemble_map.items() if "hrrr" in b.models]
    print(
        f"[3/4] LIVE WEATHER FEEDS  : METAR stations w/ obs={metar_ok}/{len(stations)} | "
        f"Ensemble members/station={total_members_sample} | HRRR US stations={','.join(hrrr_stations) or 'NONE'}"
    )

    # Build diagnostic ladders anchored around actual live METAR/ensemble if Gamma was unreachable
    orderbooks = {}
    if diagnostic_fallback:
        for st in stations:
            m_sum = metar_map.get(st.icao)
            ens = ensemble_map.get(st.icao)
            center = 45 if st.unit == TemperatureUnit.FAHRENHEIT else 8
            if m_sum and m_sum.observed_max_unit is not None:
                center = int(round(float(m_sum.observed_max_unit)))
            elif ens and "ecmwf_ifs025" in ens.models and ens.models["ecmwf_ifs025"].member_temps_c:
                first = [v for v in ens.models["ecmwf_ifs025"].member_temps_c[0] if v is not None]
                if first:
                    c_max = max(first)
                    center = int(round(c_max * 9.0 / 5.0 + 32.0)) if st.unit == TemperatureUnit.FAHRENHEIT else int(round(c_max))
            verified_weather_events.append(_build_diagnostic_ladder_event(st.icao, center))
    else:
        for we in verified_weather_events[:10]:
            for bm in we.buckets:
                aid = bm.market.yes_asset.primary_asset_id
                bk = await clob.get_orderbook(aid)
                if bk is not None:
                    orderbooks[aid] = bk

    # 4. Run Weather Oracle + Structural Arb Scanner
    print("[4/4] WEATHER ORACLE MATRIX (LIVE METAR TRUNCATION + 133-MEMBER ENSEMBLE):")
    print("-" * 88)
    print(
        f"{'ICAO':<6} {'CITY':<12} {'DATE':<11} {'METAR MAX':<11} {'ENS MEAN+/-SD':<16} "
        f"{'MEMB':<5} {'HRRR':<5} {'TOP BUCKET':<16} {'FAIR':<7} {'SIGNAL':<10}"
    )
    print("-" * 88)
    now_utc = datetime.now(timezone.utc)
    for we in verified_weather_events:
        res = oracle.evaluate_event(
            weather_event=we,
            metar_summary=metar_map.get(we.station.icao),
            ensemble_bundle=ensemble_map.get(we.station.icao),
            orderbooks_by_asset=orderbooks,
            now_utc=now_utc,
        )
        obs_str = (
            f"{res.metar_summary.observed_max_unit}{res.unit.value}"
            if res.metar_summary and res.metar_summary.observed_max_unit is not None
            else "N/A"
        )
        ens_str = f"{res.ensemble_mean_unit}+/-{res.ensemble_std_unit}{res.unit.value}"
        top_bv = max(res.bucket_valuations, key=lambda b: b.fair_prob_yes)
        print(
            f"{res.station.icao:<6} {res.station.city:<12} {res.target_date.isoformat():<11} "
            f"{obs_str:<11} {ens_str:<16} {res.ensemble_member_count:<5} "
            f"{'YES' if res.hrrr_used else 'NO':<5} {top_bv.bucket.label:<16} "
            f"{top_bv.fair_prob_yes:<7.4f} {res.action_signal.value:<10}"
        )

    arb_opps = arb_scanner.scan_all(gamma_arb_raw, orderbooks, now_utc=now_utc)
    print("-" * 88)
    print(f"STRUCTURAL ARB RADAR      : {len(arb_opps)} verified opportunities above buffer")
    print("=" * 88)


if __name__ == "__main__":
    asyncio.run(run_dry_scan())
