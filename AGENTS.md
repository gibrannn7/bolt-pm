# AGENTS.md - Engineering Standards for BOLT-PM v1.0

## Non-Negotiable Architecture Rules
1. **Clean Architecture Dependency Direction:**
   - `src/domain/` MUST remain 100% pure Python stdlib (`decimal`, `dataclasses`, `datetime`, `enum`, `typing`, `abc`). Zero third-party or I/O imports.
   - `src/use_cases/` MUST NOT import from `src/infrastructure/` or `dashboard/`. All external I/O enters through `src/domain/interfaces.py`.
   - `dashboard/api/` MUST open SQLite strictly in read-only URI mode (`?mode=ro`) and never mutate database tables.
2. **Numeric Precision:**
   - Use `decimal.Decimal` for all prices, shares, balances, fees, edges, probabilities in DTOs/entities, sizing, and PnL.
   - Never delegate probability estimation or trade sizing to an LLM.
3. **Zero-Emoji Policy:**
   - Strictly zero emojis or Unicode pictographs anywhere in code, logs, Telegram alerts, UI components, tests, or Markdown files.
   - Enforced automatically by `tests/unit/test_clean_architecture_and_zero_emojis.py`.
4. **Polymarket Protocol V2 & Compliance Rules:**
   - Never pass both `position_id` and `token_id` in the same live order payload.
   - Always enforce bounded `startTs` and `endTs` when querying `/prices-history` (never `interval=max`).
   - Geoblock verification MUST fail closed in `EXECUTION_MODE=LIVE`.
5. **Station Resolution Safety (Fail-Closed):**
   - Never silently guess a city's airport from its city name when the market description omits or conflicts with the verified ICAO station registry (`KLGA` != `KJFK`, `KDAL` != `KDFW`, `KHOU` != `KIAH`, `EGLC` != `EGLL`).
6. **Mandatory Verification Commands Before Merging/Deploying:**
   - `python -X faulthandler -m pytest -v -p no:cacheprovider -o faulthandler_timeout=30`
   - `cd dashboard/web && npm ci && npm run build`
   - `python scripts/backtest_pm.py --offline-fixture`
   - `python scripts/dry_scan_live.py`
