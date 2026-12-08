"""Pydantic Settings v2 configuration for BOLT-PM v1.0."""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core runtime
    execution_mode: Literal["PAPER", "LIVE"] = Field(default="PAPER")
    initial_paper_equity_usd: Decimal = Field(default=Decimal("1000.00"))
    sqlite_db_path: str = Field(default="data/bolt_pm.db")
    log_level: str = Field(default="INFO")
    log_file_path: str = Field(default="logs/bolt_pm.log")

    # Polymarket endpoints & chain
    gamma_api_base_url: str = Field(default="https://gamma-api.polymarket.com")
    clob_api_base_url: str = Field(default="https://clob.polymarket.com")
    geoblock_api_url: str = Field(default="https://polymarket.com/api/geoblock")
    polygon_chain_id: int = Field(default=137)

    # Live execution credentials (never required in PAPER mode)
    polymarket_private_key: str = Field(default="")
    polymarket_funder_address: str = Field(default="")
    polymarket_signature_type: int = Field(default=0)

    # Free weather API endpoints
    metar_api_url: str = Field(default="https://aviationweather.gov/api/data/metar")
    open_meteo_ensemble_url: str = Field(
        default="https://ensemble-api.open-meteo.com/v1/ensemble"
    )
    open_meteo_forecast_url: str = Field(
        default="https://api.open-meteo.com/v1/forecast"
    )
    open_meteo_historical_forecast_url: str = Field(
        default="https://historical-forecast-api.open-meteo.com/v1/forecast"
    )
    open_meteo_archive_url: str = Field(
        default="https://archive-api.open-meteo.com/v1/archive"
    )

    # Polling intervals and network pacing
    scan_interval_sec: int = Field(default=45, ge=5)
    metar_poll_interval_sec: int = Field(default=180, ge=30)
    ensemble_poll_interval_sec: int = Field(default=900, ge=60)
    settlement_poll_interval_sec: int = Field(default=300, ge=30)
    gamma_page_delay_sec: float = Field(default=0.35, ge=0.0)
    http_timeout_sec: float = Field(default=20.0, gt=1.0)
    gamma_max_pages: int = Field(default=5, ge=1, le=50)

    # Quantitative edge gates
    min_maker_edge: Decimal = Field(default=Decimal("0.08"))
    min_taker_edge: Decimal = Field(default=Decimal("0.10"))
    min_model_prob: Decimal = Field(default=Decimal("0.12"))
    dead_bucket_min_no_prob: Decimal = Field(default=Decimal("0.96"))
    dead_bucket_max_no_ask: Decimal = Field(default=Decimal("0.92"))
    min_arb_edge_buffer: Decimal = Field(default=Decimal("0.015"))

    # Fractional Kelly & hard portfolio risk guardrails
    kelly_fraction: Decimal = Field(default=Decimal("0.25"))
    max_single_bucket_pct: Decimal = Field(default=Decimal("0.03"))
    max_event_cluster_pct: Decimal = Field(default=Decimal("0.07"))
    max_portfolio_exposure_pct: Decimal = Field(default=Decimal("0.45"))
    min_book_depth_usd: Decimal = Field(default=Decimal("25.00"))
    daily_drawdown_limit_pct: Decimal = Field(default=Decimal("0.08"))
    drawdown_pause_hours: int = Field(default=12, ge=1)

    # Maker lifecycle & settlement timing
    max_maker_order_age_min: int = Field(default=20, ge=1)
    maker_requote_fair_shift: Decimal = Field(default=Decimal("0.03"))
    settlement_post_midnight_buffer_min: int = Field(default=90, ge=15)

    # Dashboard read-only sidecar
    dashboard_host: str = Field(default="0.0.0.0")
    dashboard_port: int = Field(default=8081, ge=1024, le=65535)

    # Telegram C2
    telegram_bot_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")
    telegram_polling_enabled: bool = Field(default=False)

    @field_validator("execution_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: str) -> str:
        return str(value).strip().upper()

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        return str(value).strip().upper()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
