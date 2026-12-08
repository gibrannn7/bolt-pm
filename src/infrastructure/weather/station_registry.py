"""Authoritative Polymarket ICAO station registry and fail-closed market parser."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import logging
import re
from typing import Optional
from zoneinfo import ZoneInfo

from src.domain.entities import (
    PolymarketEvent,
    StationMetadata,
    TemperatureBucket,
    WeatherBucketMarket,
    WeatherEvent,
)
from src.domain.enums import BucketBoundType, TemperatureUnit

logger = logging.getLogger(__name__)

# Authoritative verified registry of Polymarket airport settlement stations.
# Explicitly distinguishes non-obvious resolving stations (KLGA vs JFK, KDAL vs DFW,
# KHOU vs IAH, EGLC vs Heathrow).
VERIFIED_STATIONS: dict[str, StationMetadata] = {
    # --- US Stations (Fahrenheit) ---
    "KLGA": StationMetadata(
        icao="KLGA",
        city="New York",
        station_name="LaGuardia Airport",
        latitude=40.7769,
        longitude=-73.8740,
        timezone="America/New_York",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("laguardia", "la guardia", "new york laguardia", "klga"),
    ),
    "KORD": StationMetadata(
        icao="KORD",
        city="Chicago",
        station_name="Chicago O'Hare International Airport",
        latitude=41.9742,
        longitude=-87.9073,
        timezone="America/Chicago",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("o'hare", "ohare", "chicago o'hare", "kord"),
    ),
    "KDAL": StationMetadata(
        icao="KDAL",
        city="Dallas",
        station_name="Dallas Love Field",
        latitude=32.8471,
        longitude=-96.8518,
        timezone="America/Chicago",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("love field", "dallas love", "kdal"),
    ),
    "KHOU": StationMetadata(
        icao="KHOU",
        city="Houston",
        station_name="William P. Hobby Airport",
        latitude=29.6454,
        longitude=-95.2789,
        timezone="America/Chicago",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("hobby airport", "william p. hobby", "houston hobby", "khou"),
    ),
    "KMIA": StationMetadata(
        icao="KMIA",
        city="Miami",
        station_name="Miami International Airport",
        latitude=25.7959,
        longitude=-80.2870,
        timezone="America/New_York",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("miami international", "miami airport", "kmia"),
    ),
    "KATL": StationMetadata(
        icao="KATL",
        city="Atlanta",
        station_name="Hartsfield-Jackson Atlanta International Airport",
        latitude=33.6407,
        longitude=-84.4277,
        timezone="America/New_York",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("hartsfield", "hartsfield-jackson", "atlanta international", "katl"),
    ),
    "KLAX": StationMetadata(
        icao="KLAX",
        city="Los Angeles",
        station_name="Los Angeles International Airport",
        latitude=33.9416,
        longitude=-118.4085,
        timezone="America/Los_Angeles",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("los angeles international", "lax airport", "klax"),
    ),
    "KSEA": StationMetadata(
        icao="KSEA",
        city="Seattle",
        station_name="Seattle-Tacoma International Airport",
        latitude=47.4502,
        longitude=-122.3088,
        timezone="America/Los_Angeles",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("seattle-tacoma", "sea-tac", "seatac", "ksea"),
    ),
    "KDEN": StationMetadata(
        icao="KDEN",
        city="Denver",
        station_name="Denver International Airport",
        latitude=39.8561,
        longitude=-104.6737,
        timezone="America/Denver",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("denver international", "denver airport", "kden"),
    ),
    "KSFO": StationMetadata(
        icao="KSFO",
        city="San Francisco",
        station_name="San Francisco International Airport",
        latitude=37.6213,
        longitude=-122.3790,
        timezone="America/Los_Angeles",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("san francisco international", "sfo airport", "ksfo"),
    ),
    "KAUS": StationMetadata(
        icao="KAUS",
        city="Austin",
        station_name="Austin-Bergstrom International Airport",
        latitude=30.1975,
        longitude=-97.6664,
        timezone="America/Chicago",
        unit=TemperatureUnit.FAHRENHEIT,
        country="US",
        is_us=True,
        aliases=("austin-bergstrom", "bergstrom", "kaus"),
    ),
    # --- International Stations (Celsius) ---
    "EGLC": StationMetadata(
        icao="EGLC",
        city="London",
        station_name="London City Airport",
        latitude=51.5053,
        longitude=0.0553,
        timezone="Europe/London",
        unit=TemperatureUnit.CELSIUS,
        country="GB",
        is_us=False,
        aliases=("london city airport", "london city", "eglc"),
    ),
    "RKSI": StationMetadata(
        icao="RKSI",
        city="Seoul",
        station_name="Incheon International Airport",
        latitude=37.4602,
        longitude=126.4407,
        timezone="Asia/Seoul",
        unit=TemperatureUnit.CELSIUS,
        country="KR",
        is_us=False,
        aliases=("incheon international", "seoul incheon", "incheon airport", "rksi"),
    ),
    "ZSPD": StationMetadata(
        icao="ZSPD",
        city="Shanghai",
        station_name="Shanghai Pudong International Airport",
        latitude=31.1443,
        longitude=121.8083,
        timezone="Asia/Shanghai",
        unit=TemperatureUnit.CELSIUS,
        country="CN",
        is_us=False,
        aliases=("pudong", "shanghai pudong", "zspd"),
    ),
    "ZBAA": StationMetadata(
        icao="ZBAA",
        city="Beijing",
        station_name="Beijing Capital International Airport",
        latitude=40.0799,
        longitude=116.6031,
        timezone="Asia/Shanghai",
        unit=TemperatureUnit.CELSIUS,
        country="CN",
        is_us=False,
        aliases=("beijing capital", "capital international airport", "zbaa"),
    ),
    "LTFM": StationMetadata(
        icao="LTFM",
        city="Istanbul",
        station_name="Istanbul Airport",
        latitude=41.2753,
        longitude=28.7519,
        timezone="Europe/Istanbul",
        unit=TemperatureUnit.CELSIUS,
        country="TR",
        is_us=False,
        aliases=("istanbul airport", "ltfm"),
    ),
    "LIMC": StationMetadata(
        icao="LIMC",
        city="Milan",
        station_name="Milan Malpensa Airport",
        latitude=45.6306,
        longitude=8.7281,
        timezone="Europe/Rome",
        unit=TemperatureUnit.CELSIUS,
        country="IT",
        is_us=False,
        aliases=("malpensa", "milan malpensa", "limc"),
    ),
    "SAEZ": StationMetadata(
        icao="SAEZ",
        city="Buenos Aires",
        station_name="Ministro Pistarini International Airport",
        latitude=-34.8222,
        longitude=-58.5358,
        timezone="America/Argentina/Buenos_Aires",
        unit=TemperatureUnit.CELSIUS,
        country="AR",
        is_us=False,
        aliases=("ezeiza", "ministro pistarini", "pistarini", "saez"),
    ),
    "SBGR": StationMetadata(
        icao="SBGR",
        city="Sao Paulo",
        station_name="Sao Paulo/Guarulhos International Airport",
        latitude=-23.4356,
        longitude=-46.4731,
        timezone="America/Sao_Paulo",
        unit=TemperatureUnit.CELSIUS,
        country="BR",
        is_us=False,
        aliases=("guarulhos", "sao paulo/guarulhos", "sbgr"),
    ),
    "MMMX": StationMetadata(
        icao="MMMX",
        city="Mexico City",
        station_name="Mexico City International Airport",
        latitude=19.4361,
        longitude=-99.0719,
        timezone="America/Mexico_City",
        unit=TemperatureUnit.CELSIUS,
        country="MX",
        is_us=False,
        aliases=("benito juarez", "mexico city international", "mmmx"),
    ),
}

# Known conflicting airport tokens that must NEVER be silently remapped to our stations.
_CONFLICTING_STATIONS: tuple[str, ...] = (
    "kjfk",
    "jfk airport",
    "john f. kennedy",
    "central park",
    "egll",
    "heathrow",
    "kdfw",
    "dallas/fort worth",
    "kiah",
    "george bush intercontinental",
    "kmdw",
    "midway airport",
    "rkss",
    "gimpo",
    "zsss",
    "hongqiao",
    "ltba",
    "ataturk",
    "liml",
    "linate",
    "sabe",
    "aeroparque",
    "sbsp",
    "congonhas",
)

_EXPLICIT_ICAO_RE = re.compile(
    r"\b([A-Z]{4})\b"
)

_MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_MDY_DATE_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?\b",
    re.IGNORECASE,
)
_DMY_DATE_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\.?(?:,?\s+(20\d{2}))?\b",
    re.IGNORECASE,
)

# Common English 4-letter uppercase words that are NOT ICAO codes.
_NON_ICAO_WORDS = {
    "HIGH",
    "TEMP",
    "NOAA",
    "WMOA",
    "ASOS",
    "AWOS",
    "THIS",
    "THAT",
    "WILL",
    "FROM",
    "WITH",
    "DATE",
    "TIME",
    "DATA",
    "DAYS",
    "ONLY",
    "YES.",
    "CITY",
    "AREA",
    "LOCAL",
    "UTC.",
    "HTTP",
    "HTML",
    "JSON",
    "SPEC",
    "NONE",
    "NULL",
    "TRUE",
    "BOTH",
    "EACH",
    "WHEN",
    "THAN",
    "OVER",
    "MORE",
    "LESS",
    "MOST",
    "YEAR",
    "HOUR",
    "MAX.",
}


def get_station_by_icao(icao: str) -> Optional[StationMetadata]:
    """Return StationMetadata for a verified ICAO code, or None."""
    return VERIFIED_STATIONS.get(icao.strip().upper())


def _detect_unit(text: str, bucket_texts: tuple[str, ...] = ()) -> Optional[TemperatureUnit]:
    """Detect unambiguous temperature unit (F or C) from description and bucket labels."""
    combined = " ".join([text, *bucket_texts])
    has_f = bool(
        re.search(r"°\s*F\b|\bdegrees?\s+fahrenheit\b|\bfahrenheit\b|\b\d+\s*F\b", combined, re.IGNORECASE)
    )
    has_c = bool(
        re.search(r"°\s*C\b|\bdegrees?\s+celsius\b|\bcelsius\b|\b\d+\s*C\b", combined, re.IGNORECASE)
    )
    if has_f and not has_c:
        return TemperatureUnit.FAHRENHEIT
    if has_c and not has_f:
        return TemperatureUnit.CELSIUS
    # If description mentions both (e.g. "converted from Celsius to Fahrenheit"), inspect bucket labels first
    if bucket_texts:
        b_joined = " ".join(bucket_texts)
        bf = bool(re.search(r"°\s*F\b|\b\d+\s*F\b", b_joined, re.IGNORECASE))
        bc = bool(re.search(r"°\s*C\b|\b\d+\s*C\b", b_joined, re.IGNORECASE))
        if bf and not bc:
            return TemperatureUnit.FAHRENHEIT
        if bc and not bf:
            return TemperatureUnit.CELSIUS
    return None


def _extract_target_date(
    text: str,
    end_date_utc: Optional[datetime],
    station_tz: str,
) -> Optional[date]:
    """Extract target local calendar date from title/question/description."""
    iso_m = _ISO_DATE_RE.search(text)
    if iso_m:
        try:
            return date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        except ValueError:
            pass

    anchor_year = (
        end_date_utc.astimezone(ZoneInfo(station_tz)).year
        if end_date_utc is not None
        else datetime.now(ZoneInfo(station_tz)).year
    )

    mdy_m = _MDY_DATE_RE.search(text)
    if mdy_m:
        month = _MONTHS[mdy_m.group(1).lower()]
        day = int(mdy_m.group(2))
        year = int(mdy_m.group(3)) if mdy_m.group(3) else anchor_year
        try:
            return date(year, month, day)
        except ValueError:
            pass

    dmy_m = _DMY_DATE_RE.search(text)
    if dmy_m:
        day = int(dmy_m.group(1))
        month = _MONTHS[dmy_m.group(2).lower()]
        year = int(dmy_m.group(3)) if dmy_m.group(3) else anchor_year
        try:
            return date(year, month, day)
        except ValueError:
            pass

    if end_date_utc is not None:
        return end_date_utc.astimezone(ZoneInfo(station_tz)).date()
    return None


def parse_weather_market_metadata(
    title: str,
    question: str,
    description: str,
    end_date_utc: Optional[datetime],
    bucket_labels: tuple[str, ...] = (),
) -> Optional[tuple[StationMetadata, TemperatureUnit, date]]:
    """Fail-closed parser extracting verified (StationMetadata, unit, target_date).

    Returns None whenever station, unit, or target date cannot be verified unambiguously
    from the market resolution description.
    """
    desc_lower = description.lower()
    full_text = f"{title} {question} {description}"

    # 1. Fail-closed if description explicitly references a conflicting non-registry airport
    for conflict in _CONFLICTING_STATIONS:
        if conflict in desc_lower:
            logger.debug("Skipping weather market due to conflicting station reference '%s'", conflict)
            return None

    # 2. Check explicit 4-letter ICAO codes in description first (highest authority)
    matched_station: Optional[StationMetadata] = None
    explicit_icaos = [
        tok
        for tok in _EXPLICIT_ICAO_RE.findall(description)
        if tok in VERIFIED_STATIONS
    ]
    unique_icaos = set(explicit_icaos)
    if len(unique_icaos) > 1:
        logger.debug("Skipping weather market due to multiple conflicting ICAOs: %s", unique_icaos)
        return None
    if len(unique_icaos) == 1:
        matched_station = VERIFIED_STATIONS[next(iter(unique_icaos))]
    else:
        # Check if description mentions an explicit UNKNOWN uppercase ICAO code in station context
        unknown_icao_ctx = re.search(
            r"(?i:station|icao|airport|metar|code)[^A-Za-z0-9]{1,10}\(?([A-Z]{4})\b",
            description,
        )
        if unknown_icao_ctx:
            cand = unknown_icao_ctx.group(1).upper()
            if (
                cand not in VERIFIED_STATIONS
                and cand not in _NON_ICAO_WORDS
                and cand[0] in ("K", "E", "L", "R", "Z", "S", "M", "C", "Y", "W", "V", "O", "U")
            ):
                logger.debug("Skipping unverified ICAO station '%s' (fail-closed)", cand)
                return None

        # Match unambiguous station alias in description (station name MUST appear in description)
        alias_matches: list[StationMetadata] = []
        for st in VERIFIED_STATIONS.values():
            if any(alias in desc_lower for alias in st.aliases):
                alias_matches.append(st)
        if len(alias_matches) == 1:
            matched_station = alias_matches[0]
        else:
            # Fail-closed: never guess airport solely from city name without station verification
            logger.debug("Skipping weather market: station cannot be verified from description")
            return None

    # 3. Verify temperature unit unambiguously and ensure consistency with station unit
    unit = _detect_unit(full_text, bucket_labels)
    if unit is None:
        logger.debug("Skipping weather market %s: temperature unit ambiguous", matched_station.icao)
        return None
    if unit != matched_station.unit:
        logger.debug(
            "Skipping weather market %s: parsed unit %s mismatches station unit %s",
            matched_station.icao,
            unit.value,
            matched_station.unit.value,
        )
        return None

    # 4. Extract target local calendar date
    target_date = _extract_target_date(f"{title} {question} {description}", end_date_utc, matched_station.timezone)
    if target_date is None:
        return None

    return matched_station, unit, target_date


def _clean_bucket_text(raw: str) -> str:
    text = raw.strip()
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = re.sub(r"\s+", " ", text)
    return text


def extract_bucket_label_from_question(question: str) -> str:
    """Fallback bucket extractor when groupItemTitle is absent."""
    cleaned = _clean_bucket_text(question)
    # Match patterns like "be 53-54°F on", "be 52°F or below on", "be 10°C on"
    patterns = [
        r"(?:be\s+)?(-?\d+\s*°?\s*[FC]\s+or\s+(?:below|lower|less|under|higher|above|more|over))",
        r"(?:be\s+)?((?:below|under|over|above|<=|>=)\s*-?\d+\s*°?\s*[FC])",
        r"(?:be\s+)?(-?\d+\s*(?:°?\s*[FC])?\s*(?:-|to)\s*-?\d+\s*°?\s*[FC])",
        r"(?:be\s+)?(-?\d+\s*\+\s*°?\s*[FC])",
        r"(?:be\s+)?(-?\d+\s*°\s*[FC])",
    ]
    for pat in patterns:
        m = re.search(pat, cleaned, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return cleaned


def parse_temperature_bucket(
    raw_label: str, unit: TemperatureUnit
) -> Optional[TemperatureBucket]:
    """Parse Polymarket temperature bucket label into structured bounds.

    Handles:
    - '52°F or below', '52F or lower', '<= 52°F', 'Below 53°F', 'Under 53°F'
    - '53-54°F', '53°F - 54°F', '53 to 54°F', '-4 to -3°C', '-4--3°C'
    - '55°F or higher', '55°F or above', '>= 55°F', '55+°F', 'Above 54°F', 'Over 54°F'
    - '10°C', '-1°C', '53°F'
    """
    text = _clean_bucket_text(raw_label)
    if not text:
        return None

    # Validate unit compatibility if explicitly present in label
    if re.search(r"°?\s*F\b", text, re.IGNORECASE) and unit != TemperatureUnit.FAHRENHEIT:
        if not re.search(r"°?\s*C\b", text, re.IGNORECASE):
            return None
    if re.search(r"°?\s*C\b", text, re.IGNORECASE) and unit != TemperatureUnit.CELSIUS:
        if not re.search(r"°?\s*F\b", text, re.IGNORECASE):
            return None

    # 1. Lower-open: "52°F or below" / "52°F or lower" / "<= 52°F"
    m = re.match(
        r"^(-?\d+)\s*°?\s*[FC]?\s*(?:or\s+(?:below|lower|less|under)|and\s+below)$",
        text,
        re.IGNORECASE,
    )
    if m:
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.BELOW_OR_EQUAL,
            upper=int(m.group(1)),
        )

    m = re.match(r"^<=\s*(-?\d+)\s*°?\s*[FC]?$", text, re.IGNORECASE)
    if m:
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.BELOW_OR_EQUAL,
            upper=int(m.group(1)),
        )

    # Strict "Below 53°F" / "Under 53°F" -> integer <= 52
    m = re.match(r"^(?:below|under|<)\s*(-?\d+)\s*°?\s*[FC]?$", text, re.IGNORECASE)
    if m:
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.BELOW_OR_EQUAL,
            upper=int(m.group(1)) - 1,
        )

    # 2. Upper-open: "55°F or higher" / "55°F or above" / ">= 55°F" / "55+°F"
    m = re.match(
        r"^(-?\d+)\s*°?\s*[FC]?\s*(?:or\s+(?:higher|above|more|over)|and\s+(?:above|higher))$",
        text,
        re.IGNORECASE,
    )
    if m:
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.ABOVE_OR_EQUAL,
            lower=int(m.group(1)),
        )

    m = re.match(r"^(?:>=\s*(-?\d+)|(-?\d+)\s*\+)\s*°?\s*[FC]?$", text, re.IGNORECASE)
    if m:
        val = int(m.group(1) or m.group(2))
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.ABOVE_OR_EQUAL,
            lower=val,
        )

    # Strict "Above 54°F" / "Over 54°F" -> integer >= 55
    m = re.match(r"^(?:above|over|>)\s*(-?\d+)\s*°?\s*[FC]?$", text, re.IGNORECASE)
    if m:
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.ABOVE_OR_EQUAL,
            lower=int(m.group(1)) + 1,
        )

    # 3. Closed range: "53-54°F", "53°F - 54°F", "53 to 54°F", "-4 to -3°C", "-4--3°C"
    m = re.match(
        r"^(?:between\s+)?(-?\d+)\s*(?:°?\s*[FC])?\s*(?:-|to)\s*(-?\d+)\s*°?\s*[FC]?$",
        text,
        re.IGNORECASE,
    )
    if m:
        low, high = int(m.group(1)), int(m.group(2))
        if low > high:
            return None
        if low == high:
            return TemperatureBucket(
                label=text,
                unit=unit,
                bound_type=BucketBoundType.EXACT,
                lower=low,
                upper=high,
            )
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.RANGE,
            lower=low,
            upper=high,
        )

    # 4. Exact single degree: "10°C", "-1°C", "53°F", "10"
    m = re.match(r"^(-?\d+)\s*°?\s*[FC]?$", text, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        return TemperatureBucket(
            label=text,
            unit=unit,
            bound_type=BucketBoundType.EXACT,
            lower=val,
            upper=val,
        )

    return None


def _bucket_sort_key(item: WeatherBucketMarket) -> tuple[int, int]:
    b = item.bucket
    if b.bound_type == BucketBoundType.BELOW_OR_EQUAL:
        return (-100000, b.upper or 0)
    if b.bound_type == BucketBoundType.ABOVE_OR_EQUAL:
        return (100000, b.lower or 0)
    return (0, b.lower if b.lower is not None else 0)


def build_weather_event(event: PolymarketEvent) -> Optional[WeatherEvent]:
    """Parse and validate a PolymarketEvent into a verified WeatherEvent (fail-closed)."""
    if not event.markets:
        return None

    combined_desc = event.description or " ".join(m.description for m in event.markets[:2])
    sample_question = event.markets[0].question
    raw_labels = tuple(
        (m.group_item_title.strip() or extract_bucket_label_from_question(m.question))
        for m in event.markets
    )

    meta = parse_weather_market_metadata(
        title=event.title,
        question=sample_question,
        description=combined_desc,
        end_date_utc=event.end_date_utc or event.markets[0].end_date_utc,
        bucket_labels=raw_labels,
    )
    if meta is None:
        return None

    station, unit, target_date = meta
    parsed_buckets: list[WeatherBucketMarket] = []
    for mk, raw_label in zip(event.markets, raw_labels):
        bucket = parse_temperature_bucket(raw_label, unit)
        if bucket is None:
            logger.debug(
                "Skipping event %s (%s): unparseable bucket label '%s'",
                event.event_id,
                station.icao,
                raw_label,
            )
            return None
        parsed_buckets.append(WeatherBucketMarket(market=mk, bucket=bucket))

    if len(parsed_buckets) < 2:
        return None

    parsed_buckets.sort(key=_bucket_sort_key)
    return WeatherEvent(
        event=event,
        station=station,
        target_date=target_date,
        unit=unit,
        buckets=tuple(parsed_buckets),
    )
