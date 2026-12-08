"""Open-Meteo 133-member Multi-Model Ensemble + US HRRR + Historical Forecast client."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import logging
from typing import Any, Optional, Sequence
from zoneinfo import ZoneInfo

import httpx

from src.domain.dtos import EnsembleForecastBundleDTO, ModelTrajectorySetDTO
from src.domain.entities import StationMetadata, c_to_f
from src.domain.enums import TemperatureUnit
from src.domain.interfaces import IEnsembleClient

logger = logging.getLogger(__name__)

ENSEMBLE_MODELS_PARAM = "ecmwf_ifs025,ecmwf_aifs025,gfs025"


def _parse_utc_timestamps(raw_times: Sequence[str]) -> tuple[datetime, ...]:
    parsed: list[datetime] = []
    for raw in raw_times:
        text = str(raw).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        parsed.append(dt.astimezone(timezone.utc))
    return tuple(parsed)


def _classify_ensemble_column(col_name: str) -> Optional[str]:
    """Map Open-Meteo ensemble hourly response keys to canonical model names.

    Note: Open-Meteo maps query param 'gfs025' to response keys containing 'ncep_gefs025'.
    """
    if col_name == "time" or not col_name.startswith("temperature_2m"):
        return None
    lowered = col_name.lower()
    if "ecmwf_ifs025" in lowered:
        return "ecmwf_ifs025"
    if "ecmwf_aifs025" in lowered:
        return "ecmwf_aifs025"
    if "ncep_gefs025" in lowered or "gefs025" in lowered or "gfs025" in lowered:
        return "gfs025"
    return None


def parse_ensemble_station_payload(
    icao: str,
    payload: dict[str, Any],
    fetched_at_utc: datetime,
) -> EnsembleForecastBundleDTO:
    """Parse one station's Open-Meteo ensemble JSON into 133-member trajectories."""
    hourly = payload.get("hourly") or {}
    times = _parse_utc_timestamps(hourly.get("time") or [])
    grouped: dict[str, list[tuple[Optional[float], ...]]] = {}

    for key, values in hourly.items():
        model_name = _classify_ensemble_column(key)
        if model_name is None or not isinstance(values, list):
            continue
        series = tuple(float(v) if v is not None else None for v in values)
        grouped.setdefault(model_name, []).append(series)

    models: dict[str, ModelTrajectorySetDTO] = {}
    for model_name, members in grouped.items():
        models[model_name] = ModelTrajectorySetDTO(
            model_name=model_name,
            timestamps_utc=times,
            member_temps_c=tuple(members),
        )

    return EnsembleForecastBundleDTO(
        icao=icao,
        fetched_at_utc=fetched_at_utc,
        models=models,
    )


def parse_hrrr_station_payload(payload: dict[str, Any]) -> Optional[ModelTrajectorySetDTO]:
    """Parse one US station's Open-Meteo HRRR hourly payload."""
    hourly = payload.get("hourly") or {}
    raw_times = hourly.get("time") or []
    raw_temps = hourly.get("temperature_2m") or []
    if not raw_times or not raw_temps:
        return None
    times = _parse_utc_timestamps(raw_times)
    series = tuple(float(v) if v is not None else None for v in raw_temps)
    if all(v is None for v in series):
        return None
    return ModelTrajectorySetDTO(
        model_name="hrrr",
        timestamps_utc=times,
        member_temps_c=(series,),
    )


class OpenMeteoEnsembleClient(IEnsembleClient):
    """Batched free Open-Meteo Ensemble (133 members) + US HRRR + Historical API client."""

    def __init__(
        self,
        ensemble_url: str = "https://ensemble-api.open-meteo.com/v1/ensemble",
        forecast_url: str = "https://api.open-meteo.com/v1/forecast",
        historical_forecast_url: str = "https://historical-forecast-api.open-meteo.com/v1/forecast",
        archive_url: str = "https://archive-api.open-meteo.com/v1/archive",
        timeout_sec: float = 25.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._ensemble_url = ensemble_url
        self._forecast_url = forecast_url
        self._historical_forecast_url = historical_forecast_url
        self._archive_url = archive_url
        self._timeout_sec = timeout_sec
        self._http_client = http_client

    async def _fetch_json(self, url: str, params: dict[str, Any]) -> Any:
        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._timeout_sec,
            headers={"User-Agent": "BOLT-PM/1.0"},
        )
        try:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            return resp.json()
        finally:
            if close_after:
                await client.aclose()

    async def fetch_ensembles(
        self,
        stations: Sequence[StationMetadata],
        include_hrrr_for_us: bool = True,
        forecast_days: int = 3,
    ) -> dict[str, EnsembleForecastBundleDTO]:
        if not stations:
            return {}

        ordered = list({st.icao: st for st in stations}.values())
        now_utc = datetime.now(timezone.utc)
        bundles: dict[str, EnsembleForecastBundleDTO] = {}

        # Batch stations in chunks of 10 to keep response payloads compact and fast
        chunk_size = 10
        for idx in range(0, len(ordered), chunk_size):
            chunk = ordered[idx : idx + chunk_size]
            lats = ",".join(f"{st.latitude:.4f}" for st in chunk)
            lons = ",".join(f"{st.longitude:.4f}" for st in chunk)
            try:
                raw = await self._fetch_json(
                    self._ensemble_url,
                    params={
                        "latitude": lats,
                        "longitude": lons,
                        "hourly": "temperature_2m",
                        "models": ENSEMBLE_MODELS_PARAM,
                        "forecast_days": str(forecast_days),
                        "timezone": "UTC",
                    },
                )
                items = raw if isinstance(raw, list) else [raw]
                for st, item in zip(chunk, items):
                    if isinstance(item, dict):
                        bundles[st.icao] = parse_ensemble_station_payload(st.icao, item, now_utc)
            except Exception as exc:
                logger.warning("Open-Meteo ensemble batch failed: %s", exc)

        # Supplement US stations with high-res NCEP HRRR CONUS for 0-18h precision
        if include_hrrr_for_us:
            us_stations = [st for st in ordered if st.is_us and st.icao in bundles]
            if us_stations:
                lats = ",".join(f"{st.latitude:.4f}" for st in us_stations)
                lons = ",".join(f"{st.longitude:.4f}" for st in us_stations)
                try:
                    raw_hrrr = await self._fetch_json(
                        self._forecast_url,
                        params={
                            "latitude": lats,
                            "longitude": lons,
                            "hourly": "temperature_2m",
                            "models": "ncep_hrrr_conus",
                            "forecast_days": "2",
                            "timezone": "UTC",
                        },
                    )
                    items = raw_hrrr if isinstance(raw_hrrr, list) else [raw_hrrr]
                    for st, item in zip(us_stations, items):
                        if not isinstance(item, dict):
                            continue
                        hrrr_set = parse_hrrr_station_payload(item)
                        if hrrr_set is not None:
                            existing = bundles[st.icao]
                            updated_models = {**existing.models, "hrrr": hrrr_set}
                            bundles[st.icao] = EnsembleForecastBundleDTO(
                                icao=existing.icao,
                                fetched_at_utc=existing.fetched_at_utc,
                                models=updated_models,
                            )
                except Exception as exc:
                    logger.warning("Open-Meteo HRRR supplement failed: %s", exc)

        return bundles

    async def fetch_historical_daily_max(
        self,
        station: StationMetadata,
        start_date: date,
        end_date: date,
        use_archive_actual: bool = False,
    ) -> dict[date, Decimal]:
        """Fetch historical forecast or archive actual local-day max temps for backtesting."""
        url = self._archive_url if use_archive_actual else self._historical_forecast_url
        raw = await self._fetch_json(
            url,
            params={
                "latitude": f"{station.latitude:.4f}",
                "longitude": f"{station.longitude:.4f}",
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "hourly": "temperature_2m",
                "timezone": "UTC",
            },
        )
        hourly = raw.get("hourly") or {}
        times = _parse_utc_timestamps(hourly.get("time") or [])
        temps = hourly.get("temperature_2m") or []
        tz = ZoneInfo(station.timezone)

        by_day: dict[date, list[Decimal]] = {}
        for dt_utc, temp_val in zip(times, temps):
            if temp_val is None:
                continue
            local_d = dt_utc.astimezone(tz).date()
            c_val = Decimal(str(temp_val))
            unit_val = c_to_f(c_val) if station.unit == TemperatureUnit.FAHRENHEIT else c_val
            by_day.setdefault(local_d, []).append(unit_val)

        return {
            d: max(vals).quantize(Decimal("0.01"))
            for d, vals in by_day.items()
            if vals
        }
