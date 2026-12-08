"""Unit tests for aviationweather.gov METAR RMK T-group tenths & local timezone filtering."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from src.infrastructure.weather.metar_client import (
    parse_metar_record,
    parse_rmk_t_group_c,
    summarize_station_metars,
)
from src.infrastructure.weather.station_registry import VERIFIED_STATIONS


def test_parse_rmk_t_group_positive_and_negative_tenths() -> None:
    raw_pos = "METAR KLGA 081851Z 25010KT 10SM FEW050 12/04 A3012 RMK AO2 SLP201 T01220039"
    assert parse_rmk_t_group_c(raw_pos) == Decimal("12.2")

    raw_neg = "METAR KORD 081251Z 31012KT 10SM CLR M04/M09 A3025 RMK AO2 T10441089"
    assert parse_rmk_t_group_c(raw_neg) == Decimal("-4.4")

    # International METAR without RMK T-group returns None (falls back to headline integer)
    raw_intl = "METAR EGLC 081420Z AUTO 24008KT 9999 SCT030 09/04 Q1024"
    assert parse_rmk_t_group_c(raw_intl) is None


def test_metar_local_midnight_boundary_filtering_and_speci_exclusion() -> None:
    klga = VERIFIED_STATIONS["KLGA"]  # America/New_York (UTC-5 in December)

    # Dec 8 local time in New York spans:
    # 2026-12-08T05:00:00Z (00:00 EST) to 2026-12-09T04:59:59Z (23:59 EST)
    records = [
        # 2026-12-08 04:51Z -> 2026-12-07 23:51 EST (PREVIOUS local day -> MUST EXCLUDE)
        {
            "icaoId": "KLGA",
            "obsTime": int(datetime(2026, 12, 8, 4, 51, tzinfo=timezone.utc).timestamp()),
            "temp": 20,
            "metarType": "METAR",
            "rawOb": "METAR KLGA 080451Z 18005KT 10SM CLR 20/10 A3000 RMK AO2 T02000100",
        },
        # 2026-12-08 18:51Z -> 2026-12-08 13:51 EST (TARGET local day: 12.2 C = 53.96 F)
        {
            "icaoId": "KLGA",
            "obsTime": int(datetime(2026, 12, 8, 18, 51, tzinfo=timezone.utc).timestamp()),
            "temp": 12,
            "metarType": "METAR",
            "rawOb": "METAR KLGA 081851Z 25010KT 10SM FEW050 12/04 A3012 RMK AO2 T01220039",
        },
        # SPECI report during target day -> excluded by default for routine METAR settlement
        {
            "icaoId": "KLGA",
            "obsTime": int(datetime(2026, 12, 8, 19, 15, tzinfo=timezone.utc).timestamp()),
            "temp": 15,
            "metarType": "SPECI",
            "rawOb": "SPECI KLGA 081915Z 25015KT 10SM SCT040 15/04 A3011 RMK AO2 T01500040",
        },
        # 2026-12-09 03:51Z -> 2026-12-08 22:51 EST (STILL Dec 8 local! 10.6 C = 51.08 F)
        {
            "icaoId": "KLGA",
            "obsTime": int(datetime(2026, 12, 9, 3, 51, tzinfo=timezone.utc).timestamp()),
            "temp": 11,
            "metarType": "METAR",
            "rawOb": "METAR KLGA 090351Z 26006KT 10SM CLR 11/03 A3015 RMK AO2 T01060028",
        },
        # 2026-12-09 05:51Z -> 2026-12-09 00:51 EST (NEXT local day -> MUST EXCLUDE)
        {
            "icaoId": "KLGA",
            "obsTime": int(datetime(2026, 12, 9, 5, 51, tzinfo=timezone.utc).timestamp()),
            "temp": 25,
            "metarType": "METAR",
            "rawOb": "METAR KLGA 090551Z 26006KT 10SM CLR 25/03 A3015 RMK AO2 T02500028",
        },
    ]

    summary = summarize_station_metars(klga, target_date=date(2026, 12, 8), raw_records=records)
    assert summary.observation_count == 2
    assert summary.has_t_group_precision is True
    assert summary.observed_max_c == Decimal("12.2")
    assert summary.observed_max_unit == Decimal("53.96")
    assert summary.latest_temp_unit == Decimal("51.08")


def test_international_celsius_metar_parsing_timezone_rksi() -> None:
    rksi = VERIFIED_STATIONS["RKSI"]  # Asia/Seoul (UTC+9)
    # 2026-12-08 16:00Z = 2026-12-09 01:00 KST (belongs to Dec 9, NOT Dec 8)
    rec = {
        "icaoId": "RKSI",
        "obsTime": int(datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc).timestamp()),
        "temp": 4,
        "metarType": "METAR",
        "rawOb": "METAR RKSI 081600Z 32005KT 9999 FEW030 04/M02 Q1026",
    }
    parsed = parse_metar_record(rec, station=rksi)
    assert parsed is not None
    assert parsed.local_date == date(2026, 12, 9)
    assert parsed.temp_unit == Decimal("4.00")
    assert parsed.has_t_group_precision is False
