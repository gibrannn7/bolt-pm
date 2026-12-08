"""BOLT-PM v1.0 main asynchronous runtime entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from src.config.settings import Settings, get_settings
from src.domain.enums import ExecutionMode
from src.infrastructure.logging_setup import setup_logging
from src.infrastructure.notifications.telegram_c2 import TelegramC2Notifier
from src.infrastructure.persistence.repositories import SqliteStateRepository
from src.infrastructure.polymarket.clob_client import PolymarketClobClient
from src.infrastructure.polymarket.gamma_client import PolymarketGammaClient
from src.infrastructure.polymarket.geoblock import PolymarketGeoblockClient
from src.infrastructure.weather.metar_client import AviationWeatherMetarClient
from src.infrastructure.weather.open_meteo_client import OpenMeteoEnsembleClient
from src.infrastructure.weather.station_registry import (
    build_weather_event,
    get_station_by_icao,
    parse_temperature_bucket,
)
from src.use_cases.bot_orchestrator import BoltPmOrchestrator

logger = logging.getLogger(__name__)


def build_orchestrator(settings: Settings) -> tuple[BoltPmOrchestrator, TelegramC2Notifier]:
    """Wire concrete infrastructure adapters into the pure orchestrator."""
    repo = SqliteStateRepository(settings.sqlite_db_path)
    geoblock = PolymarketGeoblockClient(
        url=settings.geoblock_api_url,
        timeout_sec=settings.http_timeout_sec,
    )
    gamma = PolymarketGammaClient(
        base_url=settings.gamma_api_base_url,
        timeout_sec=settings.http_timeout_sec,
        page_delay_sec=settings.gamma_page_delay_sec,
        max_pages=settings.gamma_max_pages,
    )
    clob = PolymarketClobClient(
        base_url=settings.clob_api_base_url,
        mode=ExecutionMode(settings.execution_mode),
        chain_id=settings.polygon_chain_id,
        private_key=settings.polymarket_private_key,
        funder_address=settings.polymarket_funder_address,
        signature_type=settings.polymarket_signature_type,
        geoblock_client=geoblock,
        timeout_sec=settings.http_timeout_sec,
    )
    metar = AviationWeatherMetarClient(
        api_url=settings.metar_api_url,
        timeout_sec=settings.http_timeout_sec,
    )
    ensemble = OpenMeteoEnsembleClient(
        ensemble_url=settings.open_meteo_ensemble_url,
        forecast_url=settings.open_meteo_forecast_url,
        historical_forecast_url=settings.open_meteo_historical_forecast_url,
        archive_url=settings.open_meteo_archive_url,
        timeout_sec=settings.http_timeout_sec,
    )
    notifier = TelegramC2Notifier(
        bot_token=settings.telegram_bot_token,
        chat_id=settings.telegram_chat_id,
    )
    orchestrator = BoltPmOrchestrator(
        settings=settings,
        geoblock_client=geoblock,
        gamma_client=gamma,
        clob_client=clob,
        metar_client=metar,
        ensemble_client=ensemble,
        repository=repo,
        weather_event_builder=build_weather_event,
        station_lookup=get_station_by_icao,
        bucket_parser=parse_temperature_bucket,
        notifier=notifier,
    )
    return orchestrator, notifier


async def run_engine(once: bool = False) -> int:
    settings = get_settings()
    setup_logging(level=settings.log_level, log_file=settings.log_file_path)
    orchestrator, notifier = build_orchestrator(settings)

    try:
        await orchestrator.startup()
    except Exception as exc:
        logger.error("Engine startup aborted: %s", exc)
        return 1

    if once:
        summary = await orchestrator.run_cycle()
        logger.info("Single cycle completed: %s", summary)
        return 0

    stop_event = asyncio.Event()

    def _handle_stop() -> None:
        logger.info("Shutdown signal received; stopping BOLT-PM loop")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_stop)
        except NotImplementedError:
            pass

    c2_handlers = {
        cmd: orchestrator.handle_c2_command
        for cmd in ("/status", "/positions", "/cities", "/pause", "/resume", "/export")
    }

    while not stop_event.is_set():
        try:
            summary = await orchestrator.run_cycle()
            logger.info("Scan cycle summary: %s", summary)
            if settings.telegram_polling_enabled and notifier.enabled:
                await notifier.poll_commands_once(c2_handlers)
        except Exception as exc:
            logger.exception("Unhandled error in scan cycle: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=float(settings.scan_interval_sec))
        except asyncio.TimeoutError:
            continue

    logger.info("BOLT-PM engine stopped cleanly.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="BOLT-PM v1.0 Quantitative Polymarket Engine")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run startup checks and one full scan/execution cycle, then exit.",
    )
    args = parser.parse_args()
    exit_code = asyncio.run(run_engine(once=args.once))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
