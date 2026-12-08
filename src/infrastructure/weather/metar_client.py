"""Official aviationweather.gov METAR client with RMK T-group tenths & local-day filtering."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging
import re
from typing import Any, Optional, Sequence
from zoneinfo import ZoneInfo

import httpx

from src.domain.dtos import MetarDailySummaryDTO, MetarObservationDTO
from src.domain.entities import StationMetadata, c_to_f
from src.domain.enums import TemperatureUnit
from src.domain.interfaces import IMetarClient

logger = logging.getLogger(__name__)

# US METAR RMK high-precision temperature group: e.g. RMK ... T01220056 -> +12.2 C; T10441089 -> -4.4 C
_RMK_T_GROUP_RE = re.compile(r"\bT([01])(\d{3})(?:[01]\d{3})?\b")
# Headline METAR temp/dewpoint group: e.g. 07/03, M02/M06, 15/M01
_BODY_TEMP_RE = re.compile(r"(?:^|\s)(M?\d{2})/(?:M?\d{2}|//)(?:\s|$)")


def parse_rmk_t_group_c(raw_ob: str) -> Optional[Decimal]:
    """Extract high-precision tenths Celsius temperature from METAR RMK T-group."""
    if not raw_ob or "RMK" not in raw_ob:
        return None
    _, rmk_part = raw_ob.split("RMK", 1)
    match = _RMK_T_GROUP_RE.search(rmk_part)
    if not match:
        return None
    sign = Decimal("-1") if match.group(1) == "1" else Decimal("1")
    tenths = Decimal(int(match.group(2))) / Decimal("10")
    return (sign * tenths).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def parse_body_temp_c(raw_ob: str) -> Optional[Decimal]:
    """Extract integer headline temperature in Celsius from METAR body."""
    if not raw_ob:
        return None
    body_part = raw_ob.split("RMK", 1)[0]
    match = _BODY_TEMP_RE.search(body_part)
    if not match:
        return None
    tok = match.group(1)
    if tok.startswith("M"):
        return Decimal(-int(tok[1:]))
    return Decimal(int(tok))


def parse_metar_record(
    record: dict[str, Any],
    station: StationMetadata,
    include_speci: bool = False,
) -> Optional[MetarObservationDTO]:
    """Parse a single JSON record from aviationweather.gov/api/data/metar."""
    icao = str(record.get("icaoId") or "").strip().upper()
    if icao != station.icao:
        return None

    raw_ob = str(record.get("rawOb") or "").strip()
    metar_type = str(record.get("metarType") or "").strip().upper()
    is_speci = metar_type == "SPECI" or raw_ob.startswith("SPECI ")
    if is_speci and not include_speci:
        return None

    # Parse observation UTC timestamp
    obs_dt_utc: Optional[datetime] = None
    obs_time_raw = record.get("obsTime")
    if obs_time_raw is not None:
        try:
            obs_dt_utc = datetime.fromtimestamp(int(obs_time_raw), tz=timezone.utc)
        except (ValueError, TypeError):
            obs_dt_utc = None
    if obs_dt_utc is None and record.get("reportTime"):
        rt = str(record["reportTime"]).strip()
        if rt.endswith("Z"):
            rt = rt[:-1] + "+00:00"
        try:
            obs_dt_utc = datetime.fromisoformat(rt).astimezone(timezone.utc)
        except ValueError:
            return None
    if obs_dt_utc is None:
        return None

    # Priority 1: RMK T-group exact tenths Celsius; Priority 2: JSON 'temp' field; Priority 3: body temp
    t_group_c = parse_rmk_t_group_c(raw_ob)
    has_t_group = t_group_c is not None

    temp_c: Optional[Decimal] = t_group_c
    if temp_c is None and record.get("temp") is not None:
        try:
            temp_c = Decimal(str(record["temp"]))
        except (InvalidOperation, ValueError, TypeError):
            temp_c = None
    if temp_c is None:
        temp_c = parse_body_temp_c(raw_ob)
    if temp_c is None:
        return None

    tz = ZoneInfo(station.timezone)
    local_dt = obs_dt_utc.astimezone(tz)

    if station.unit == TemperatureUnit.FAHRENHEIT:
        temp_unit = c_to_f(temp_c).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        temp_unit = temp_c.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return MetarObservationDTO(
        icao=icao,
        obs_time_utc=obs_dt_utc,
        local_date=local_dt.date(),
        raw_ob=raw_ob,
        is_speci=is_speci,
        temp_c=temp_c,
        temp_unit=temp_unit,
        unit=station.unit,
        has_t_group_precision=has_t_group,
    )


def summarize_station_metars(
    station: StationMetadata,
    target_date: date,
    raw_records: Sequence[dict[str, Any]],
    include_speci: bool = False,
) -> MetarDailySummaryDTO:
    """Filter raw METAR records strictly to station local midnight-to-midnight calendar day."""
    obs_list: list[MetarObservationDTO] = []
    for rec in raw_records:
        parsed = parse_metar_record(rec, station=station, include_speci=include_speci)
        if parsed is None:
            continue
        if parsed.local_date == target_date:
            obs_list.append(parsed)

    obs_list.sort(key=lambda o: o.obs_time_utc)
    if not obs_list:
        return MetarDailySummaryDTO(
            icao=station.icao,
            target_date=target_date,
            unit=station.unit,
            observed_max_c=None,
            observed_max_unit=None,
            latest_temp_unit=None,
            latest_obs_utc=None,
            observation_count=0,
            has_t_group_precision=False,
            observations=(),
        )

    max_obs = max(obs_list, key=lambda o: o.temp_c)
    latest_obs = obs_list[-1]
    return MetarDailySummaryDTO(
        icao=station.icao,
        target_date=target_date,
        unit=station.unit,
        observed_max_c=max_obs.temp_c,
        observed_max_unit=max_obs.temp_unit,
        latest_temp_unit=latest_obs.temp_unit,
        latest_obs_utc=latest_obs.obs_time_utc,
        observation_count=len(obs_list),
        has_t_group_precision=max_obs.has_t_group_precision,
        observations=tuple(obs_list),
    )


class AviationWeatherMetarClient(IMetarClient):
    """Batched official aviationweather.gov METAR client (free, unauthenticated)."""

    def __init__(
        self,
        api_url: str = "https://aviationweather.gov/api/data/metar",
        timeout_sec: float = 15.0,
        include_speci: bool = False,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._api_url = api_url
        self._timeout_sec = timeout_sec
        self._include_speci = include_speci
        self._http_client = http_client

    async def fetch_daily_summaries(
        self,
        stations: Sequence[StationMetadata],
        target_dates_by_icao: dict[str, date],
        hours: int = 24,
    ) -> dict[str, MetarDailySummaryDTO]:
        if not stations:
            return {}

        unique_stations = {st.icao: st for st in stations}
        ids_param = ",".join(sorted(unique_stations.keys()))

        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._timeout_sec,
            headers={"User-Agent": "BOLT-PM/1.0"},
        )
        try:
            resp = await client.get(
                self._api_url,
                params={"ids": ids_param, "hours": str(hours), "format": "json"},
            )
            resp.raise_for_status()
            payload = resp.json()
            records = payload if isinstance(payload, list) else []
        except Exception as exc:
            logger.warning("METAR batch fetch failed for %s: %s", ids_param, exc)
            records = []
        finally:
            if close_after:
                await client.aclose()

        records_by_icao: dict[str, list[dict[str, Any]]] = {}
        for rec in records:
            if isinstance(rec, dict):
                code = str(rec.get("icaoId") or "").strip().upper()
                if code:
                    records_by_icao.setdefault(code, []).append(rec)

        summaries: dict[str, MetarDailySummaryDTO] = {}
        for icao, st in unique_stations.items():
            t_date = target_dates_by_icao.get(icao)
            if t_date is None:
                t_date = datetime.now(ZoneInfo(st.timezone)).date()
            summaries[icao] = summarize_station_metars(
                station=st,
                target_date=t_date,
                raw_records=records_by_icao.get(icao, ()),
                include_speci=self._include_speci,
            )
        return summaries
