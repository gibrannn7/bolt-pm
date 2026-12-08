"""SQLite WAL schema and connection management for BOLT-PM."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import aiosqlite


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS bot_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL,
    equity_usd TEXT NOT NULL,
    starting_day_equity_usd TEXT NOT NULL,
    daily_realized_pnl_usd TEXT NOT NULL,
    geoblock_status TEXT NOT NULL DEFAULT 'UNKNOWN',
    geoblock_country TEXT NOT NULL DEFAULT '',
    paused_until_utc TEXT,
    manual_paused INTEGER NOT NULL DEFAULT 0,
    ws_health TEXT NOT NULL DEFAULT 'POLLING_OK',
    last_scan_utc TEXT,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS equity_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp_utc TEXT NOT NULL,
    equity_usd TEXT NOT NULL,
    open_exposure_usd TEXT NOT NULL,
    realized_pnl_usd TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_equity_ledger_ts ON equity_ledger(timestamp_utc);

CREATE TABLE IF NOT EXISTS weather_snapshots (
    station_icao TEXT NOT NULL,
    target_date TEXT NOT NULL,
    event_id TEXT NOT NULL,
    city TEXT NOT NULL,
    local_time_iso TEXT NOT NULL,
    unit TEXT NOT NULL,
    metar_obs_max TEXT,
    metar_latest_temp TEXT,
    metar_obs_time TEXT,
    metar_obs_count INTEGER NOT NULL DEFAULT 0,
    ensemble_mean TEXT NOT NULL,
    ensemble_std TEXT NOT NULL,
    ensemble_members INTEGER NOT NULL DEFAULT 133,
    hrrr_used INTEGER NOT NULL DEFAULT 0,
    best_bucket_label TEXT NOT NULL,
    best_market_price TEXT NOT NULL,
    best_fair_prob TEXT NOT NULL,
    best_net_edge TEXT NOT NULL,
    action_signal TEXT NOT NULL,
    model_weights_json TEXT NOT NULL,
    buckets_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (station_icao, target_date)
);

CREATE TABLE IF NOT EXISTS forecast_snapshots (
    station_icao TEXT NOT NULL,
    target_date TEXT NOT NULL,
    per_model_probs_json TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    PRIMARY KEY (station_icao, target_date)
);

CREATE TABLE IF NOT EXISTS arb_opportunities (
    arb_id TEXT PRIMARY KEY,
    arb_type TEXT NOT NULL,
    event_id TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    legs_json TEXT NOT NULL,
    sum_ask_cost TEXT NOT NULL,
    total_fees_per_set TEXT NOT NULL,
    net_edge TEXT NOT NULL,
    max_executable_sets TEXT NOT NULL,
    max_notional_usd TEXT NOT NULL,
    detected_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_arb_detected ON arb_opportunities(detected_at DESC);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    external_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    strategy TEXT NOT NULL,
    protocol_version TEXT NOT NULL,
    event_id TEXT NOT NULL,
    market_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    station_icao TEXT,
    target_date TEXT,
    bucket_label TEXT NOT NULL,
    trade_side TEXT NOT NULL,
    order_type TEXT NOT NULL,
    limit_price TEXT NOT NULL,
    fair_prob_at_entry TEXT NOT NULL,
    shares TEXT NOT NULL,
    filled_shares TEXT NOT NULL,
    avg_fill_price TEXT NOT NULL,
    fee_usd TEXT NOT NULL,
    queue_ahead_shares TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_updated ON orders(updated_at DESC);

CREATE TABLE IF NOT EXISTS positions (
    position_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    strategy TEXT NOT NULL,
    event_id TEXT NOT NULL,
    market_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    station_icao TEXT,
    target_date TEXT,
    bucket_label TEXT NOT NULL,
    trade_side TEXT NOT NULL,
    shares TEXT NOT NULL,
    avg_entry_price TEXT NOT NULL,
    total_cost_usd TEXT NOT NULL,
    entry_fee_usd TEXT NOT NULL,
    current_fair_prob TEXT NOT NULL,
    current_mark_price TEXT NOT NULL,
    status TEXT NOT NULL,
    settled_payout_usd TEXT NOT NULL,
    realized_pnl_usd TEXT NOT NULL,
    settlement_temp TEXT,
    opened_at TEXT NOT NULL,
    settled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_positions_opened ON positions(opened_at DESC);

CREATE TABLE IF NOT EXISTS brier_scores (
    station_icao TEXT NOT NULL,
    target_date TEXT NOT NULL,
    model_name TEXT NOT NULL,
    brier_score TEXT NOT NULL,
    settled_bucket TEXT NOT NULL,
    settled_temp TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    PRIMARY KEY (station_icao, target_date, model_name)
);
CREATE INDEX IF NOT EXISTS idx_brier_model ON brier_scores(model_name);
"""


class SqliteConnectionFactory:
    """Factory creating WAL-mode async read/write or strict read-only connections."""

    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)

    def ensure_parent_dir(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    async def open_rw(self) -> aiosqlite.Connection:
        self.ensure_parent_dir()
        conn = await aiosqlite.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def open_ro_sync(self) -> sqlite3.Connection:
        """Open SQLite strictly in read-only URI mode (?mode=ro)."""
        resolved = self.db_path.resolve().as_posix()
        uri = f"file:{resolved}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn
