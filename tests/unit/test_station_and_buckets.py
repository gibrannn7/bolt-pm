"""Unit tests for ICAO station registry, fail-closed parsing, and temperature buckets."""

from __future__ import annotations

from datetime import date, datetime, timezone

from src.domain.entities import PolymarketEvent
from src.domain.enums import BucketBoundType, TemperatureUnit
from src.infrastructure.weather.station_registry import (
    VERIFIED_STATIONS,
    build_weather_event,
    parse_temperature_bucket,
    parse_weather_market_metadata,
)


def test_verified_station_registry_contains_all_20_required_airports() -> None:
    expected_us = {"KLGA", "KORD", "KDAL", "KHOU", "KMIA", "KATL", "KLAX", "KSEA", "KDEN", "KSFO", "KAUS"}
    expected_intl = {"EGLC", "RKSI", "ZSPD", "ZBAA", "LTFM", "LIMC", "SAEZ", "SBGR", "MMMX"}

    assert expected_us.issubset(VERIFIED_STATIONS.keys())
    assert expected_intl.issubset(VERIFIED_STATIONS.keys())

    for code in expected_us:
        assert VERIFIED_STATIONS[code].unit == TemperatureUnit.FAHRENHEIT
        assert VERIFIED_STATIONS[code].is_us is True
    for code in expected_intl:
        assert VERIFIED_STATIONS[code].unit == TemperatureUnit.CELSIUS
        assert VERIFIED_STATIONS[code].is_us is False


def test_fail_closed_rejects_conflicting_non_resolving_airports() -> None:
    # JFK or Central Park must NOT silently resolve to KLGA
    jfk = parse_weather_market_metadata(
        title="Highest temperature in NYC on Dec 8, 2026",
        question="Highest temp in NYC on Dec 8",
        description="Resolves via JFK Airport (KJFK) observations in degrees Fahrenheit.",
        end_date_utc=datetime(2026, 12, 9, 4, 59, tzinfo=timezone.utc),
    )
    assert jfk is None

    heathrow = parse_weather_market_metadata(
        title="Highest temperature in London on Dec 8, 2026",
        question="Highest temp in London on Dec 8",
        description="Resolves via London Heathrow (EGLL) observations in degrees Celsius.",
        end_date_utc=datetime(2026, 12, 8, 23, 59, tzinfo=timezone.utc),
    )
    assert heathrow is None

    dfw = parse_weather_market_metadata(
        title="Highest temperature in Dallas on Dec 8, 2026",
        question="Highest temp in Dallas",
        description="Resolves via Dallas/Fort Worth International (KDFW) in °F.",
        end_date_utc=datetime(2026, 12, 9, 5, 59, tzinfo=timezone.utc),
    )
    assert dfw is None


def test_fail_closed_rejects_city_name_without_station_verification_or_unit_mismatch() -> None:
    ambiguous = parse_weather_market_metadata(
        title="Highest temperature in New York on December 8, 2026",
        question="Will NYC reach 50°F?",
        description="Resolves using official daily weather reading in Fahrenheit.",
        end_date_utc=datetime(2026, 12, 9, 4, 59, tzinfo=timezone.utc),
    )
    assert ambiguous is None

    wrong_unit = parse_weather_market_metadata(
        title="Highest temperature in London on December 8, 2026",
        question="London City temp",
        description="Resolves using London City Airport (EGLC) in degrees Fahrenheit.",
        end_date_utc=datetime(2026, 12, 8, 23, 59, tzinfo=timezone.utc),
    )
    assert wrong_unit is None


def test_verified_description_parsing_us_and_international() -> None:
    klga = parse_weather_market_metadata(
        title="Highest temperature in NYC on Dec 8",
        question="Will the highest temperature in NYC be 53-54°F on Dec 8?",
        description="Official METAR source: LaGuardia Airport (KLGA) measured in °F.",
        end_date_utc=datetime(2026, 12, 9, 4, 59, tzinfo=timezone.utc),
    )
    assert klga is not None
    st, unit, tdate = klga
    assert st.icao == "KLGA"
    assert unit == TemperatureUnit.FAHRENHEIT
    assert tdate == date(2026, 12, 8)

    eglc = parse_weather_market_metadata(
        title="Highest temperature in London on December 8, 2026",
        question="Will London reach 10°C?",
        description="Measured at London City Airport using aviationweather.gov METAR in Celsius.",
        end_date_utc=datetime(2026, 12, 8, 23, 59, tzinfo=timezone.utc),
    )
    assert eglc is not None
    assert eglc[0].icao == "EGLC"
    assert eglc[1] == TemperatureUnit.CELSIUS
    assert eglc[2] == date(2026, 12, 8)


def test_bucket_label_parsing_all_variants() -> None:
    b1 = parse_temperature_bucket("52°F or below", TemperatureUnit.FAHRENHEIT)
    assert b1 is not None
    assert b1.bound_type == BucketBoundType.BELOW_OR_EQUAL
    assert b1.upper == 52
    assert b1.contains_settled_int(52) is True
    assert b1.contains_settled_int(53) is False

    b2 = parse_temperature_bucket("53-54°F", TemperatureUnit.FAHRENHEIT)
    assert b2 is not None
    assert b2.bound_type == BucketBoundType.RANGE
    assert (b2.lower, b2.upper) == (53, 54)
    assert b2.contains_settled_int(53) is True
    assert b2.contains_settled_int(54) is True
    assert b2.contains_settled_int(55) is False

    b3 = parse_temperature_bucket("55°F or higher", TemperatureUnit.FAHRENHEIT)
    assert b3 is not None
    assert b3.bound_type == BucketBoundType.ABOVE_OR_EQUAL
    assert b3.lower == 55
    assert b3.contains_settled_int(55) is True
    assert b3.contains_settled_int(54) is False

    b4 = parse_temperature_bucket("10°C", TemperatureUnit.CELSIUS)
    assert b4 is not None
    assert b4.bound_type == BucketBoundType.EXACT
    assert b4.contains_settled_int(10) is True
    assert b4.contains_settled_int(9) is False

    b5 = parse_temperature_bucket("-4 to -3°C", TemperatureUnit.CELSIUS)
    assert b5 is not None
    assert b5.bound_type == BucketBoundType.RANGE
    assert (b5.lower, b5.upper) == (-4, -3)

    b6 = parse_temperature_bucket("Below 50°F", TemperatureUnit.FAHRENHEIT)
    assert b6 is not None
    assert b6.bound_type == BucketBoundType.BELOW_OR_EQUAL
    assert b6.upper == 49

    b7 = parse_temperature_bucket("11+°C", TemperatureUnit.CELSIUS)
    assert b7 is not None
    assert b7.bound_type == BucketBoundType.ABOVE_OR_EQUAL
    assert b7.lower == 11


def test_build_weather_event_full(sample_klga_event: PolymarketEvent) -> None:
    we = build_weather_event(sample_klga_event)
    assert we is not None
    assert we.station.icao == "KLGA"
    assert we.target_date == date(2026, 12, 8)
    assert len(we.buckets) == 6
    assert we.buckets[0].bucket.bound_type == BucketBoundType.BELOW_OR_EQUAL
    assert we.buckets[-1].bucket.bound_type == BucketBoundType.ABOVE_OR_EQUAL
