"""Read-only FastAPI Dashboard Sidecar for BOLT-PM v1.0 (Port 8081).

Strictly opens SQLite in read-only URI mode (?mode=ro) and NEVER writes to the database.
"""

from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
from typing import Any, Generator, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from src.config.settings import get_settings


def _build_ro_uri(db_path: Path) -> str:
    resolved = db_path.resolve().as_posix()
    return f"file:{resolved}?mode=ro"


@contextmanager
def open_readonly_db(db_path: Path) -> Generator[Optional[sqlite3.Connection], None, None]:
    """Open SQLite strictly ?mode=ro. Yields None if DB file does not exist yet."""
    if not db_path.exists():
        yield None
        return
    conn = sqlite3.connect(
        _build_ro_uri(db_path),
        uri=True,
        timeout=5.0,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _safe_dec(val: Any, default: str = "0") -> Decimal:
    if val is None or val == "":
        return Decimal(default)
    try:
        return Decimal(str(val))
    except Exception:
        return Decimal(default)


def create_app(db_path_override: Optional[str] = None) -> FastAPI:
    """Create the read-only FastAPI dashboard application."""
    settings = get_settings()
    db_path = Path(db_path_override or settings.sqlite_db_path)

    app = FastAPI(
        title="BOLT-PM v1.0 Read-Only Quant Telemetry API",
        version="1.0.0",
        docs_url="/api/docs",
        redoc_url=None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def get_health() -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {
                    "status": "WAITING_FOR_ENGINE",
                    "db_mode": "ro",
                    "db_exists": False,
                    "ws_health": "INITIALIZING",
                }
            row = conn.execute("SELECT mode, ws_health, last_scan_utc FROM bot_state WHERE id = 1").fetchone()
            return {
                "status": "OK",
                "db_mode": "ro",
                "db_exists": True,
                "mode": row["mode"] if row else settings.execution_mode,
                "ws_health": row["ws_health"] if row else "INITIALIZING",
                "last_scan_utc": row["last_scan_utc"] if row else None,
            }

    @app.get("/api/overview")
    def get_overview() -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {
                    "mode": settings.execution_mode,
                    "equity_usd": str(settings.initial_paper_equity_usd),
                    "initial_equity_usd": str(settings.initial_paper_equity_usd),
                    "net_pnl_usd": "0.00",
                    "daily_realized_pnl_usd": "0.00",
                    "win_rate_pct": "0.00",
                    "settled_wins": 0,
                    "settled_losses": 0,
                    "oracle_brier": None,
                    "market_brier": None,
                    "open_exposure_usd": "0.00",
                    "open_exposure_pct": "0.00",
                    "open_positions_count": 0,
                    "open_orders_count": 0,
                    "geoblock_status": "UNKNOWN",
                    "geoblock_country": "",
                    "ws_health": "WAITING_FOR_ENGINE",
                    "manual_paused": False,
                    "paused_until_utc": None,
                    "last_scan_utc": None,
                    "last_error": "",
                    "equity_curve": [],
                }

            state = conn.execute("SELECT * FROM bot_state WHERE id = 1").fetchone()
            equity = _safe_dec(state["equity_usd"] if state else settings.initial_paper_equity_usd)
            initial_eq = settings.initial_paper_equity_usd
            daily_pnl = _safe_dec(state["daily_realized_pnl_usd"] if state else "0.00")

            # Settled trade statistics
            settled_rows = conn.execute(
                "SELECT status, realized_pnl_usd FROM positions WHERE status IN ('SETTLED_WIN', 'SETTLED_LOSS')"
            ).fetchall()
            wins = sum(1 for r in settled_rows if r["status"] == "SETTLED_WIN")
            losses = sum(1 for r in settled_rows if r["status"] == "SETTLED_LOSS")
            total_settled = wins + losses
            win_rate = (
                (Decimal(wins) / Decimal(total_settled) * Decimal("100")).quantize(Decimal("0.01"))
                if total_settled > 0
                else Decimal("0.00")
            )
            net_pnl = sum((_safe_dec(r["realized_pnl_usd"]) for r in settled_rows), Decimal("0.00"))

            # Open exposure across OPEN positions and OPEN/PARTIAL resting orders
            open_pos_rows = conn.execute(
                "SELECT total_cost_usd FROM positions WHERE status = 'OPEN'"
            ).fetchall()
            open_ord_rows = conn.execute(
                "SELECT shares, filled_shares, limit_price FROM orders WHERE status IN ('OPEN', 'PARTIAL')"
            ).fetchall()

            pos_exp = sum((_safe_dec(r["total_cost_usd"]) for r in open_pos_rows), Decimal("0.00"))
            ord_exp = sum(
                (
                    max(Decimal("0"), _safe_dec(r["shares"]) - _safe_dec(r["filled_shares"]))
                    * _safe_dec(r["limit_price"])
                    for r in open_ord_rows
                ),
                Decimal("0.00"),
            )
            total_exp = (pos_exp + ord_exp).quantize(Decimal("0.01"))
            exp_pct = (
                (total_exp / equity * Decimal("100")).quantize(Decimal("0.01"))
                if equity > 0
                else Decimal("0.00")
            )

            # Oracle vs Market Brier averages
            brier_rows = conn.execute(
                """
                SELECT model_name, AVG(CAST(brier_score AS REAL)) AS avg_brier
                FROM brier_scores
                WHERE model_name IN ('ensemble_oracle', 'market_baseline')
                GROUP BY model_name
                """
            ).fetchall()
            brier_map = {
                r["model_name"]: f"{float(r['avg_brier']):.4f}"
                for r in brier_rows
                if r["avg_brier"] is not None
            }

            curve_rows = conn.execute(
                """
                SELECT timestamp_utc, equity_usd, open_exposure_usd, realized_pnl_usd
                FROM equity_ledger
                ORDER BY id DESC
                LIMIT 120
                """
            ).fetchall()
            curve = [dict(r) for r in reversed(curve_rows)]

            return {
                "mode": state["mode"] if state else settings.execution_mode,
                "equity_usd": f"{equity:.2f}",
                "initial_equity_usd": f"{initial_eq:.2f}",
                "net_pnl_usd": f"{net_pnl:.2f}",
                "daily_realized_pnl_usd": f"{daily_pnl:.2f}",
                "win_rate_pct": f"{win_rate:.2f}",
                "settled_wins": wins,
                "settled_losses": losses,
                "oracle_brier": brier_map.get("ensemble_oracle"),
                "market_brier": brier_map.get("market_baseline"),
                "open_exposure_usd": f"{total_exp:.2f}",
                "open_exposure_pct": f"{exp_pct:.2f}",
                "open_positions_count": len(open_pos_rows),
                "open_orders_count": len(open_ord_rows),
                "geoblock_status": state["geoblock_status"] if state else "UNKNOWN",
                "geoblock_country": state["geoblock_country"] if state else "",
                "ws_health": state["ws_health"] if state else "INITIALIZING",
                "manual_paused": bool(state["manual_paused"]) if state else False,
                "paused_until_utc": state["paused_until_utc"] if state else None,
                "last_scan_utc": state["last_scan_utc"] if state else None,
                "last_error": state["last_error"] if state else "",
                "equity_curve": curve,
            }

    @app.get("/api/weather-matrix")
    def get_weather_matrix() -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {"cities": []}
            rows = conn.execute(
                """
                SELECT * FROM weather_snapshots
                ORDER BY
                    CASE action_signal
                        WHEN 'LOCK-IN' THEN 0
                        WHEN 'MAKER EDGE' THEN 1
                        ELSE 2
                    END,
                    CAST(best_net_edge AS REAL) DESC,
                    station_icao ASC
                """
            ).fetchall()
            cities = []
            for r in rows:
                cities.append(
                    {
                        "station_icao": r["station_icao"],
                        "target_date": r["target_date"],
                        "event_id": r["event_id"],
                        "city": r["city"],
                        "local_time_iso": r["local_time_iso"],
                        "unit": r["unit"],
                        "metar_obs_max": r["metar_obs_max"],
                        "metar_latest_temp": r["metar_latest_temp"],
                        "metar_obs_time": r["metar_obs_time"],
                        "metar_obs_count": r["metar_obs_count"],
                        "ensemble_mean": r["ensemble_mean"],
                        "ensemble_std": r["ensemble_std"],
                        "ensemble_members": r["ensemble_members"],
                        "hrrr_used": bool(r["hrrr_used"]),
                        "best_bucket_label": r["best_bucket_label"],
                        "best_market_price": r["best_market_price"],
                        "best_fair_prob": r["best_fair_prob"],
                        "best_net_edge": r["best_net_edge"],
                        "action_signal": r["action_signal"],
                        "model_weights": json.loads(r["model_weights_json"]),
                        "buckets": json.loads(r["buckets_json"]),
                        "updated_at": r["updated_at"],
                    }
                )
            return {"cities": cities}

    @app.get("/api/arb-radar")
    def get_arb_radar() -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {"opportunities": []}
            rows = conn.execute(
                """
                SELECT * FROM arb_opportunities
                ORDER BY detected_at DESC, CAST(net_edge AS REAL) DESC
                LIMIT 50
                """
            ).fetchall()
            opps = []
            for r in rows:
                opps.append(
                    {
                        "arb_id": r["arb_id"],
                        "arb_type": r["arb_type"],
                        "event_id": r["event_id"],
                        "title": r["title"],
                        "category": r["category"],
                        "legs": json.loads(r["legs_json"]),
                        "sum_ask_cost": r["sum_ask_cost"],
                        "total_fees_per_set": r["total_fees_per_set"],
                        "net_edge": r["net_edge"],
                        "max_executable_sets": r["max_executable_sets"],
                        "max_notional_usd": r["max_notional_usd"],
                        "detected_at": r["detected_at"],
                    }
                )
            return {"opportunities": opps}

    @app.get("/api/orders")
    def get_orders(limit: int = 100) -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {"orders": []}
            rows = conn.execute(
                "SELECT * FROM orders ORDER BY updated_at DESC LIMIT ?",
                (min(max(limit, 1), 500),),
            ).fetchall()
            return {"orders": [dict(r) for r in rows]}

    @app.get("/api/positions")
    def get_positions(limit: int = 150) -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {"open": [], "settled": []}
            open_rows = conn.execute(
                "SELECT * FROM positions WHERE status = 'OPEN' ORDER BY opened_at DESC LIMIT ?",
                (min(max(limit, 1), 500),),
            ).fetchall()
            settled_rows = conn.execute(
                "SELECT * FROM positions WHERE status != 'OPEN' ORDER BY settled_at DESC LIMIT ?",
                (min(max(limit, 1), 500),),
            ).fetchall()
            return {
                "open": [dict(r) for r in open_rows],
                "settled": [dict(r) for r in settled_rows],
            }

    @app.get("/api/brier-leaderboard")
    def get_brier_leaderboard() -> dict[str, Any]:
        with open_readonly_db(db_path) as conn:
            if conn is None:
                return {"models": []}
            rows = conn.execute(
                """
                SELECT
                    model_name,
                    COUNT(*) AS sample_count,
                    AVG(CAST(brier_score AS REAL)) AS avg_brier,
                    MIN(CAST(brier_score AS REAL)) AS best_brier,
                    MAX(CAST(brier_score AS REAL)) AS worst_brier,
                    MAX(scored_at) AS last_scored_at
                FROM brier_scores
                GROUP BY model_name
                ORDER BY avg_brier ASC
                """
            ).fetchall()
            models = [
                {
                    "model_name": r["model_name"],
                    "sample_count": r["sample_count"],
                    "avg_brier": f"{float(r['avg_brier']):.4f}" if r["avg_brier"] is not None else None,
                    "best_brier": f"{float(r['best_brier']):.4f}" if r["best_brier"] is not None else None,
                    "worst_brier": f"{float(r['worst_brier']):.4f}" if r["worst_brier"] is not None else None,
                    "last_scored_at": r["last_scored_at"],
                }
                for r in rows
            ]
            return {"models": models}

    # Serve compiled React SPA if present
    dist_dir = Path(__file__).resolve().parent.parent / "web" / "dist"
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> FileResponse:
            target = dist_dir / full_path
            if full_path and target.exists() and target.is_file():
                return FileResponse(str(target))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
