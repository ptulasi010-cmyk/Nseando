# Node709-Master v7.1.11 — Follow-up audit

Date: 2026-12-23
Base: v7.1.10-Corrected

## Fix applied

The NSE Desk's `Settings` used `initial_capital=₹10,00,000` and `base_risk_per_trade_pct=0.50%`, while the launcher wrote `INITIAL_CAPITAL_INR=₹1,00,00,000` and `MAX_RISK_PER_TRADE_PCT=1.0`. Pydantic Settings did not map those names to the desk's fields. The desk could therefore start with a different virtual account and risk setting than the project configuration reported.

The fix sets the desk defaults to ₹1 crore / 1.0%, supports canonical environment names (`INITIAL_CAPITAL`, `BASE_RISK_PER_TRADE_PCT`) and the prior launcher aliases (`INITIAL_CAPITAL_INR`, `MAX_RISK_PER_TRADE_PCT`), updates `.env.example`, and adds three regression tests.

## Validation performed

- New configuration tests: **3 passed**.
- Python `compileall`: passed.
- Paper-only guardrail audit: **0 issues**.
- Effective default settings verified: `10000000.00` capital and `1.00` risk percent.
- Archive hygiene: no database files, SQLite files, Python bytecode, or runtime state files included.

## Validation limitation

The complete 334-test baseline suite could not be validated in this execution environment because the environment does not have the pinned project dependencies installed (`feedparser`, `apscheduler`, among others), and outbound package installation is unavailable. These packages are present in `app/requirements.txt`; GitHub Actions installs that file before running the suite. The earlier test errors are therefore environment dependency-import failures, not proof of a missing release dependency. Run the full suite in the project's installed virtual environment or CI before deployment.

No authenticated broker session, live market-data entitlement, Telegram production credential, or real-money order path was tested. Paper-only guardrail audit passed; this is not a certification of strategy profitability or production readiness.
