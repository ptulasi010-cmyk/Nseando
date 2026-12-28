# Node709-Master v7.2.0 — Rebuilt Production-Hardened Release Notes

Date: 2026-12-28
Base: Node709-Master v7.2.0-rc1-AuditCandidate

## Fixes Applied in v7.2.0 Rebuild
1. **Clean Release Packaging & Version Sync:** Renamed root folder to `Node709-Master-v7.2.0/`, stripped all `__pycache__` / `*.pyc` artifacts, and updated `app/version.py` to `7.2.0`.
2. **Eliminated Unclosed SQLite Connections (`ResourceWarning`):** Wrapped SQLite connections in `contextlib.closing(...)` across `app/ultimate_runtime.py` and `app/tier_outcome_logger.py`, and added context-manager support (`__enter__`/`__exit__`) to `_StdlibSqliteSession` in `app/database.py`.
3. **Durable Webhook Replay Protection & Rate Limiting:** Upgraded `SeenSignatureCache` and `SlidingWindowRateLimiter` in `app/security_hardening.py` with optional SQLite WAL persistence (`db_path`) so replay and rate-limit state survives process restarts and is shared across workers.
4. **Secret Hygiene & Constant-Time Auth:** Added `validate_strong_secret()` in `app/security_hardening.py` rejecting empty, short, low-entropy, or placeholder secrets, and replaced `!=` with `hmac.compare_digest()` on webhook secret checks in `app/nse_desk/desk_main.py`.
5. **EOD Square-Off Config Parity:** Aligned `Settings.intraday_squareoff` in `app/nse_desk/config.py` to `15:29` matching `EOD_SQUAREOFF_1529` in `app/nse_desk/desk_main.py`.
6. **Resilient RSS Parsing Fallback:** Added a stdlib `xml.etree.ElementTree` RSS fallback in `app/nse_desk/desk_main.py` when `feedparser` is unavailable in minimal environments.
7. **Production-Readiness Integration & Negative Tests:** Added `app/tests/test_v7_20_production_readiness.py` covering durable replay persistence across restarts, durable rate limiting, strong secret validation, negative `PAPER_ONLY` broker-method boundary checks, stale-feed rejection, kill-switch session cooldown, and zero `ResourceWarning` assertions.

## Execution Boundary
- `PAPER_ONLY=true` remains strictly enforced structurally and tested negatively. No live broker order-execution path exists in this codebase.
