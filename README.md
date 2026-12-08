# BOLT-PM v1.0 - Polymarket Mathematical Oracle & Structural Arbitrage Engine

Production-grade quantitative Polymarket trading, weather probability calibration, and structural arbitrage system built for December 2026 Protocol V2 (`ExchangeV3` / `position_id` / `pUSD`) and legacy V1 (`token_id` / `USDC`) markets.

## Architecture Overview
- **Engine 1 - Weather Mathematical Oracle (`src/use_cases/weather_oracle.py`):**
  - Verifies official airport resolution stations from Gamma market descriptions across 20 pre-seeded US (`F`) and International (`C`) ICAO stations (fail-closed on conflicting or unverified stations).
  - Polls free `aviationweather.gov` batched METAR feeds with US `RMK T`-group tenths parsing and strict local-timezone midnight-to-midnight filtering.
  - Polls free Open-Meteo 133-member multi-model ensembles (`ecmwf_ifs025` 51m + `ecmwf_aifs025` 51m + `gfs025`/`ncep_gefs025` 31m) supplemented by US `ncep_hrrr_conus` hourly forecasts.
  - Applies Hard METAR Lower-Bound Truncation, rounding-boundary Gaussian CDF integration, Dead-Bucket `P = 0.000` lock-in, and Dynamic Inverse-Brier Model Weighting.
- **Engine 2 - Structural & Mathematical Arbitrage Scanner (`src/use_cases/structural_arb.py`):**
  - Scans NegRisk complete-set ask sums and date-series Term-Structure Monotonicity inversions with simultaneous atomic orderbook depth verification and exact category taker fee math.
- **Risk, Sizing & Maker-First Execution (`src/use_cases/risk_engine.py`, `execution_engine.py`, `paper_simulator.py`):**
  - `0.25x` Fractional Kelly sizing with hard caps (`3%` bucket, `7%` city/event cluster, `45%` total portfolio, `$25` min depth, `-8%` daily drawdown 12h kill-switch).
  - Default `EXECUTION_MODE=PAPER` with realistic CLOB orderbook fill simulation (`0%` maker passive queue cross + exact taker ask walk).
  - Automatic post-midnight (+90m) METAR settlement and per-model Brier leaderboard scoring.
- **Read-Only Swiss-Quant Dashboard (`dashboard/api/` + `dashboard/web/`):**
  - FastAPI read-only sidecar (`?mode=ro` SQLite WAL) + React 19 / TypeScript / Vite / Tailwind dark UI on `127.0.0.1:8081`.

## Quick Start (Local Development)

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Copy configuration (defaults to safe PAPER mode)
cp .env.example .env

# 3. Run verification test suite
python -X faulthandler -m pytest -v -p no:cacheprovider -o faulthandler_timeout=30

# 4. Run deterministic 30-day offline replay backtest
python scripts/backtest_pm.py --offline-fixture

# 5. Run zero-order live diagnostic scan
python scripts/dry_scan_live.py

# 6. Build React dashboard frontend
cd dashboard/web && npm ci && npm run build
```

## Production Deployment (Tokyo VPS / 2GB RAM Host)

```bash
cp .env.example .env
# Edit .env (keep EXECUTION_MODE=PAPER initially to observe live paper fills)
docker compose up -d --build
```

- Dashboard UI & Telemetry API: `http://127.0.0.1:8081` (tunnel via SSH or reverse proxy; never conflicts with port `8080`).
- For `EXECUTION_MODE=LIVE`, install `polymarket-client>=0.12.0`, set `POLYMARKET_PRIVATE_KEY`, and verify `GET https://polymarket.com/api/geoblock` reports `blocked=false` from the VPS region.

## Documentation
- Detailed architecture and mathematical specifications: `docs/BLUEPRINT.md`
- Engineering policies and guardrails: `AGENTS.md`
