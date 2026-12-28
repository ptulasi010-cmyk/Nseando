# Node709 v7.1.0 — audit and change record

## Scope
Source-level review and automated tests of the uploaded `Node709-Master-v7_0_9-Hardened_5_rotation_fix.zip`. This release is a corrective maintenance build, not a certification of trading profitability or production exchange connectivity.

## Corrections applied

1. **Rotation feed type mismatch:** the scheduler supplied a list of candle dictionaries while the detector expected DataFrames. `rotation_bridge` now normalizes supported list/dict/DataFrame inputs.
2. **Timestamp corruption:** the scheduler previously stamped every historical candle with the same scheduler-run timestamp. It now preserves source candle timestamps; Yahoo epoch seconds are converted to timezone-aware IST timestamps.
3. **Indicator gaps:** the rotation adapter derives session VWAP, ATR14 (Wilder-style EWM), and relative volume from available OHLCV where missing. It does not fabricate values when there is insufficient history; the detector skips rows with unavailable required indicators.
4. **History truncation:** the scheduler no longer truncates rotation inputs to the latest 12 candles, which was insufficient for ATR14 and relative-volume baselines.
5. **FX override:** the USD/INR change override is now passed to the detector and included in the cycle result.
6. **Webhook secret:** removed the built-in NSE Desk secret and Pine Script default. Webhook endpoints fail closed unless `TRADINGVIEW_WEBHOOK_SECRET` contains at least 32 characters.
7. **Replay database isolation:** replay stress tests now use a temporary in-memory SQLite database rather than the configured paper database.
8. **Dependencies and tests:** pinned pandas in the NSE Desk requirements; corrected two invalid test assumptions and added three rotation regression tests.

## Validation performed

- Python compile check: passed.
- New rotation regression tests: 3 passed.
- NSE Desk integrated test module: 11 passed (included in full suite).
- Full test discovery: 194 passed, 1 skipped.
- The skipped test requires FastAPI TestClient, which was not installed in the audit runtime.
- `feedparser` and APScheduler were also unavailable in the audit runtime. Temporary no-op import shims were used to let the unit suite import the application; those integrations were not functionally tested by those shims. Both are declared in `app/requirements.txt` and must be installed from the pinned requirements for deployment.

## Known limitations / not certified

- Yahoo Finance is not an exchange-certified real-time market-data source. The default configured feed symbols still do not constitute complete NIFTY 200 coverage.
- Rotation breadth is calculated only from symbols actually supplied to the cycle. Missing sector members can distort breadth; operators should monitor `symbols_received` and `symbols_normalised` in the cycle response.
- End-to-end Angel One authentication, SmartWebSocket subscription, exchange-token freshness, and production market-data latency were not validated against live credentials.
- No real-money order execution was tested or enabled. Keep all trading in PAPER_ONLY mode.
- No 90-day walk-forward or forward paper-trading performance result is claimed by this maintenance release.

## Operator action before running

1. Install dependencies: `python -m pip install -r app/requirements.txt` from the `app` directory.
2. Set a unique `TRADINGVIEW_WEBHOOK_SECRET` of at least 32 random characters in the runtime environment / `.env`.
3. Set `PAPER_ONLY=true` and verify the application guardrail audit.
4. Confirm feed source, feed age, symbol coverage, and IST candle timestamps before enabling scheduled paper scans.
