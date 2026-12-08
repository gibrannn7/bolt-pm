# BOLT-PM v1.0 Architectural Blueprint

## 1. System Objective
BOLT-PM v1.0 is a deterministic, quantitative Polymarket trading and structural arbitrage engine built for Polymarket's December 2026 Protocol V2 (`ExchangeV3` / `position_id` / `pUSD` / EIP-712 domain v3) and legacy Protocol V1 (`CTFExchange` / `token_id` / `USDC`) markets.

It combines two strictly mathematical alpha engines with zero LLM price guessing:
1. **Engine 1 - Weather Mathematical Oracle:** Integrates official `aviationweather.gov` live METAR airport observations (including US `RMK T`-group tenths) with 133 physical/AI ensemble trajectories from Open-Meteo (`ecmwf_ifs025` 51 members + `ecmwf_aifs025` 51 members + `gfs025`/`ncep_gefs025` 31 members) plus US `ncep_hrrr_conus` hourly forecasts, Hard Physical Lower-Bound Truncation, rounding-boundary Gaussian CDF integration, Dead-Bucket Lock-In, and Dynamic Inverse-Brier Model Weighting.
2. **Engine 2 - Structural & Mathematical Arbitrage Scanner:** Detects risk-free NegRisk complete-set mispricings (`sum_i ask(YES_i) + fees < 1.00 - buffer`) and date-series Term-Structure Monotonicity inversions (`ask(YES_later) + ask(NO_earlier) + fees < 1.00 - buffer`) with simultaneous top-of-book depth verification.

---

## 2. Clean Architecture & Dependency Rules
All code adheres strictly to hexagonal / Clean Architecture boundaries enforced automatically by `tests/unit/test_clean_architecture_and_zero_emojis.py`:

```
src/config/          -> Pydantic Settings v2 only
src/domain/          -> Pure Python stdlib + Decimal + dataclasses + ABC interfaces (ZERO I/O)
src/use_cases/       -> Pure quantitative math, engines, orchestrator (depends ONLY on domain & config)
src/infrastructure/  -> External API adapters, SQLite WAL repos, Telegram C2 (implements domain ABCs)
dashboard/api/       -> FastAPI read-only sidecar opening SQLite strictly ?mode=ro (port 8081)
dashboard/web/       -> React 19 + TypeScript + Vite + Tailwind Swiss-Quant UI
scripts/             -> Historical backtester and read-only live diagnostic scanner
```

---

## 3. Quantitative Model Specifications

### 3.1 Hard METAR Lower-Bound Truncation & Dead-Bucket Rule
For every ensemble trajectory `m` in `{1..133}` (+ US same-day HRRR perturbation):

$$T_{\text{daily\_max}}^{(m)} = \max\left(T_{\text{obs\_max\_so\_far}},\; \max_{h \ge \text{now}} T_{\text{forecast}}^{(m)}(h)\right)$$

- All METAR observations are filtered strictly to the station's local midnight-to-midnight calendar day via `zoneinfo.ZoneInfo`.
- US `RMK T`-group tenths (`T0122...` -> `+12.2 C`, `T1044...` -> `-4.4 C`) take priority over whole-degree body temperatures.
- Any bucket whose upper bound falls strictly below `T_obs_max - rounding_margin` is assigned exact probability `P = 0.0000`, unlocking high-certainty `BUY NO` lock-in trades when market bids lag behind sensor updates.
- Remaining buckets are evaluated by integrating a rounding-boundary Gaussian kernel analytically via `math.erf` over continuous half-integer bounds `[lower - 0.5, upper + 0.5]`, guaranteeing normalized probabilities summing to `1.0000`.

### 3.2 Dynamic Brier-Score Model Weighting
Prior to settlement, the earliest daily probability distribution for each model (`ecmwf_ifs025`, `ecmwf_aifs025`, `gfs025`, `hrrr`, `ensemble_oracle`, `market_baseline`) is stored in `forecast_snapshots`. After local midnight + 90m, `SettlementEngine` verifies the official METAR daily high, cross-checks Gamma resolution status, settles PAPER positions, and records multi-class Brier scores:

$$\text{Brier} = \sum_{k} (p_k - y_k)^2$$

Models with lower historical Brier scores automatically receive higher bounded inverse-Brier weight (`[0.10, 0.60]`) on future runs.

### 3.3 Exact Polymarket December 2026 Fee Schedule
- Maker (`GTC` passive resting limit): strictly `0%` (`$0.00`).
- Taker (`FAK` immediate cross): `fee_per_share = factor * p * (1 - p)`:
  - `WEATHER`: `factor = 0.01` (`$0.25 / 100 shares` at `p = 0.50`)
  - `GEOPOLITICS`: `factor = 0.00` (`0%`)
  - `ECONOMICS` / `FINANCE`: `factor = 0.01`
  - `CRYPTO`: `factor = 0.025`
  - Overridden dynamically when CLOB `/fee-rate` or Gamma `takerBaseFee` specifies exact `fee_rate_bps`.

### 3.4 Fractional Kelly Sizing & Risk Guardrails
- Binary Kelly fraction: `f* = (p - c) / (1 - c)` where `c = exec_price + fee_per_share`.
- Fractional multiplier: `KELLY_FRACTION = 0.25`.
- Edge gates:
  - Maker Weather: `net_edge >= 0.08` and `P_model >= 0.12`
  - Taker Weather / METAR Lock-In: `net_edge >= 0.10` and `P_model >= 0.12`
  - Dead-Bucket `BUY NO`: `P_no >= 0.96`, `ask_no <= 0.92`, `net_edge_no >= 0.04`
  - Structural Arb: `net_edge >= 0.015` (after fees)
- Hard caps:
  - Single bucket stake: `<= 3.0%` of equity
  - Event/city cluster stake (across adjacent buckets): `<= 7.0%` of equity
  - Total open portfolio exposure: `<= 45.0%` of equity
  - Minimum visible orderbook depth: `>= $25.00`
  - Daily realized drawdown kill-switch: `-8.0%` halts new entries for `12h`

### 3.5 Protocol V2 + Geoblock Compliance
- `GET https://polymarket.com/api/geoblock` runs on startup and before every LIVE order.
- Fail-closed in `EXECUTION_MODE=LIVE`: any blocked or unreachable response immediately refuses order submission.
- Protocol V2 markets route strictly via `position_id` (`ExchangeV3` / `pUSD` / EIP-712 domain v3); legacy V1 markets route strictly via `token_id` (`CTFExchange` / `USDC`). Mutually exclusive by construction.

---

## 4. VPS Deployment Architecture (2GB RAM Shared Host)
- `bolt_pm_engine`: Python 3.12-slim, `mem_limit: 512m` (typical RSS ~55-75 MiB), writes SQLite WAL at `data/bolt_pm.db`.
- `bolt_pm_dashboard`: FastAPI + Uvicorn single worker serving static React build + read-only `/api/*`, `mem_limit: 192m` (typical RSS ~35-45 MiB), mounted `./data:/app/data:ro`, bound strictly to `127.0.0.1:8081:8081` (zero conflict with port `8080`).
