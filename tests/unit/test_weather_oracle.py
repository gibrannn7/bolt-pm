"""Unit tests for Engine 1: Weather Mathematical Oracle, Hard METAR Truncation & Brier Weights."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from src.domain.dtos import (
    EnsembleForecastBundleDTO,
    MetarDailySummaryDTO,
    ModelTrajectorySetDTO,
    OrderBookDTO,
    OrderBookLevelDTO,
)
from src.domain.entities import ONE, ZERO, PolymarketEvent
from src.domain.enums import OracleActionSignal, TemperatureUnit
from src.infrastructure.weather.open_meteo_client import parse_ensemble_station_payload
from src.infrastructure.weather.station_registry import build_weather_event
from src.use_cases.weather_oracle import (
    WeatherOracleEngine,
    compute_dynamic_brier_weights,
    compute_multiclass_brier_score,
)


def _make_133_member_bundle(
    icao: str,
    tz_name: str,
    target_date: date,
    peak_c_ifs: float,
    peak_c_aifs: float,
    peak_c_gfs: float,
    hrrr_c: float | None = None,
) -> EnsembleForecastBundleDTO:
    tz = ZoneInfo(tz_name)
    times = tuple(
        datetime(target_date.year, target_date.month, target_date.day, h, 0, tzinfo=tz).astimezone(timezone.utc)
        for h in range(24)
    )

    def _make_set(name: str, n: int, center_c: float) -> ModelTrajectorySetDTO:
        members = []
        for idx in range(n):
            offset = ((idx - (n - 1) / 2.0) / max(1.0, n)) * 1.4
            peak = center_c + offset
            # Peak occurs around 15:00 local
            series = tuple(peak - abs(h - 15) * 0.35 for h in range(24))
            members.append(series)
        return ModelTrajectorySetDTO(name, times, tuple(members))

    models = {
        "ecmwf_ifs025": _make_set("ecmwf_ifs025", 51, peak_c_ifs),
        "ecmwf_aifs025": _make_set("ecmwf_aifs025", 51, peak_c_aifs),
        "gfs025": _make_set("gfs025", 31, peak_c_gfs),
    }
    if hrrr_c is not None:
        models["hrrr"] = ModelTrajectorySetDTO(
            "hrrr",
            times,
            (tuple(hrrr_c - abs(h - 15) * 0.35 for h in range(24)),),
        )
    return EnsembleForecastBundleDTO(icao=icao, fetched_at_utc=times[10], models=models)


def test_open_meteo_133_member_key_mapping_including_ncep_gefs025() -> None:
    hourly: dict[str, object] = {"time": ["2026-12-08T12:00", "2026-12-08T18:00"]}
    hourly["temperature_2m_ecmwf_ifs025_ensemble"] = [10.0, 12.0]
    for i in range(1, 51):
        hourly[f"temperature_2m_member{i:02d}_ecmwf_ifs025_ensemble"] = [10.0, 12.0]
    hourly["temperature_2m_ecmwf_aifs025_ensemble"] = [10.0, 12.0]
    for i in range(1, 51):
        hourly[f"temperature_2m_member{i:02d}_ecmwf_aifs025_ensemble"] = [10.0, 12.0]
    # Live Open-Meteo API returns ncep_gefs025 when queried with gfs025
    hourly["temperature_2m_ncep_gefs025"] = [9.5, 11.5]
    for i in range(1, 31):
        hourly[f"temperature_2m_member{i:02d}_ncep_gefs025"] = [9.5, 11.5]

    bundle = parse_ensemble_station_payload("KLGA", {"hourly": hourly}, datetime.now(timezone.utc))
    assert len(bundle.models["ecmwf_ifs025"].member_temps_c) == 51
    assert len(bundle.models["ecmwf_aifs025"].member_temps_c) == 51
    assert len(bundle.models["gfs025"].member_temps_c) == 31
    assert bundle.total_ensemble_members == 133


def test_hard_metar_truncation_and_dead_bucket_lock_in(sample_klga_event: PolymarketEvent) -> None:
    we = build_weather_event(sample_klga_event)
    assert we is not None

    # Forecast peaks around 52 F (~11.1 C), BUT live METAR ALREADY recorded 54.1 F (12.28 C)!
    # Buckets <= 48, 49-50, 51-52 are physically DEAD (upper <= 52 < 54.1 - 0.55 = 53.55).
    bundle = _make_133_member_bundle(
        icao="KLGA",
        tz_name="America/New_York",
        target_date=date(2026, 12, 8),
        peak_c_ifs=11.1,
        peak_c_aifs=11.2,
        peak_c_gfs=11.0,
        hrrr_c=11.3,
    )
    now_utc = datetime(2026, 12, 8, 19, 30, tzinfo=timezone.utc)  # 14:30 EST
    metar = MetarDailySummaryDTO(
        icao="KLGA",
        target_date=date(2026, 12, 8),
        unit=TemperatureUnit.FAHRENHEIT,
        observed_max_c=Decimal("12.3"),
        observed_max_unit=Decimal("54.14"),
        latest_temp_unit=Decimal("54.14"),
        latest_obs_utc=now_utc,
        observation_count=12,
        has_t_group_precision=True,
    )

    # Market still lags and prices dead bucket "51-52°F" at YES bid 0.20 (NO ask = 0.80 <= 0.92!)
    books: dict[str, OrderBookDTO] = {}
    for bm in we.buckets:
        mk = bm.market
        if bm.bucket.label == "51-52°F":
            books[mk.yes_asset.primary_asset_id] = OrderBookDTO(
                asset_id=mk.yes_asset.primary_asset_id,
                bids=(OrderBookLevelDTO(Decimal("0.20"), Decimal("200")),),
                asks=(OrderBookLevelDTO(Decimal("0.22"), Decimal("200")),),
            )
            books[mk.no_asset.primary_asset_id] = OrderBookDTO(
                asset_id=mk.no_asset.primary_asset_id,
                bids=(OrderBookLevelDTO(Decimal("0.78"), Decimal("200")),),
                asks=(OrderBookLevelDTO(Decimal("0.80"), Decimal("200")),),
            )
        else:
            books[mk.yes_asset.primary_asset_id] = OrderBookDTO(
                asset_id=mk.yes_asset.primary_asset_id,
                bids=(OrderBookLevelDTO(Decimal("0.15"), Decimal("200")),),
                asks=(OrderBookLevelDTO(Decimal("0.18"), Decimal("200")),),
            )

    oracle = WeatherOracleEngine()
    res = oracle.evaluate_event(
        weather_event=we,
        metar_summary=metar,
        ensemble_bundle=bundle,
        orderbooks_by_asset=books,
        now_utc=now_utc,
    )

    assert res.ensemble_member_count == 133
    assert res.hrrr_used is True
    # Hard truncation guarantees ensemble mean >= observed daily max (54.14 F)
    assert res.ensemble_mean_unit >= Decimal("54.14")

    # Probabilities must sum strictly to 1.0000
    assert sum((bv.fair_prob_yes for bv in res.bucket_valuations), ZERO) == ONE

    by_label = {bv.bucket.label: bv for bv in res.bucket_valuations}
    # Dead buckets strictly below 54.14 - 0.55 = 53.59 have exact P = 0.0000
    assert by_label["48°F or below"].is_dead_bucket is True
    assert by_label["48°F or below"].fair_prob_yes == ZERO
    assert by_label["49-50°F"].is_dead_bucket is True
    assert by_label["49-50°F"].fair_prob_yes == ZERO
    assert by_label["51-52°F"].is_dead_bucket is True
    assert by_label["51-52°F"].fair_prob_yes == ZERO
    assert by_label["51-52°F"].is_metar_lock_in is True
    assert res.action_signal == OracleActionSignal.LOCK_IN


def test_rounding_boundary_never_overconfident_100_percent(sample_klga_event: PolymarketEvent) -> None:
    we = build_weather_event(sample_klga_event)
    assert we is not None

    # Exact boundary at 52.5 F (11.3889 C) between "51-52°F" and "53-54°F"
    bundle = _make_133_member_bundle(
        icao="KLGA",
        tz_name="America/New_York",
        target_date=date(2026, 12, 8),
        peak_c_ifs=11.3889,
        peak_c_aifs=11.3889,
        peak_c_gfs=11.3889,
    )
    oracle = WeatherOracleEngine()
    res = oracle.evaluate_event(
        weather_event=we,
        metar_summary=None,
        ensemble_bundle=bundle,
        orderbooks_by_asset={},
        now_utc=datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc),
    )
    by_label = {bv.bucket.label: bv for bv in res.bucket_valuations}
    # Both adjacent buckets share meaningful probability mass across the 52.5 F boundary
    assert Decimal("0.20") < by_label["51-52°F"].fair_prob_yes < Decimal("0.75")
    assert Decimal("0.20") < by_label["53-54°F"].fair_prob_yes < Decimal("0.75")
    assert sum((bv.fair_prob_yes for bv in res.bucket_valuations), ZERO) == ONE


def test_dynamic_brier_weighting_favors_more_accurate_model() -> None:
    models = ["ecmwf_ifs025", "ecmwf_aifs025", "gfs025"]
    hist = {
        "ecmwf_ifs025": Decimal("0.18"),
        "ecmwf_aifs025": Decimal("0.10"),  # Best calibration -> highest weight
        "gfs025": Decimal("0.36"),         # Worst calibration -> lowest weight
    }
    weights = compute_dynamic_brier_weights(models, hist)
    assert sum(weights.values(), ZERO) == ONE
    assert weights["ecmwf_aifs025"] > weights["ecmwf_ifs025"] > weights["gfs025"]
    for w in weights.values():
        assert Decimal("0.10") <= w <= Decimal("0.60")

    brier_perfect = compute_multiclass_brier_score({"A": ONE, "B": ZERO}, "A")
    assert brier_perfect == ZERO
    brier_wrong = compute_multiclass_brier_score({"A": ZERO, "B": ONE}, "A")
    assert brier_wrong == Decimal("2.000000")
