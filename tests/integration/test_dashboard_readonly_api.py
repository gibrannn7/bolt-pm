"""Integration tests for FastAPI Read-Only Dashboard Sidecar (?mode=ro SQLite)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import sqlite3
import pytest
from fastapi.testclient import TestClient

from dashboard.api.app import create_app, open_readonly_db
from src.domain.dtos import BrierScoreRecordDTO
from src.infrastructure.persistence.repositories import SqliteStateRepository


def test_dashboard_cold_boot_missing_db_never_creates_file(tmp_path) -> None:
    missing_db = tmp_path / "does_not_exist.db"
    app = create_app(db_path_override=str(missing_db))
    client = TestClient(app)

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["db_mode"] == "ro"
    assert r_health.json()["db_exists"] is False
    # Cold-boot read-only API must NEVER create the SQLite file
    assert not missing_db.exists()

    assert client.get("/api/overview").status_code == 200
    assert client.get("/api/weather-matrix").json() == {"cities": []}
    assert client.get("/api/arb-radar").json() == {"opportunities": []}
    assert client.get("/api/orders").json() == {"orders": []}
    assert client.get("/api/positions").json() == {"open": [], "settled": []}
    assert client.get("/api/brier-leaderboard").json() == {"models": []}


@pytest.mark.asyncio
async def test_dashboard_reads_populated_wal_db_and_enforces_readonly_uri(tmp_path) -> None:
    db_file = tmp_path / "dashboard_ro.db"
    repo = SqliteStateRepository(str(db_file))
    await repo.init_schema()
    await repo.get_or_create_bot_state("PAPER", Decimal("1250.50"))
    await repo.save_brier_scores(
        [
            BrierScoreRecordDTO(
                station_icao="KLGA",
                target_date="2026-12-08",
                model_name="ensemble_oracle",
                brier_score=Decimal("0.1400"),
                settled_bucket="53-54°F",
                settled_temp=Decimal("53.60"),
                scored_at_utc=datetime.now(timezone.utc),
            ),
            BrierScoreRecordDTO(
                station_icao="KLGA",
                target_date="2026-12-08",
                model_name="market_baseline",
                brier_score=Decimal("0.3200"),
                settled_bucket="53-54°F",
                settled_temp=Decimal("53.60"),
                scored_at_utc=datetime.now(timezone.utc),
            ),
        ]
    )

    # Verify strict ?mode=ro rejects writes at the SQLite engine level
    with open_readonly_db(db_file) as conn:
        assert conn is not None
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM bot_state")

    app = create_app(db_path_override=str(db_file))
    client = TestClient(app)

    overview = client.get("/api/overview").json()
    assert overview["equity_usd"] == "1250.50"
    assert overview["oracle_brier"] == "0.1400"
    assert overview["market_brier"] == "0.3200"

    lb = client.get("/api/brier-leaderboard").json()
    assert len(lb["models"]) == 2
    assert lb["models"][0]["model_name"] == "ensemble_oracle"
