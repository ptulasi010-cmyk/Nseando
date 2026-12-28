# Changelog

## v7.2.0 (Android APK packaging and CI updates)
- Added standalone Capacitor Android APK build workflow.

## v7.1.11 (NSE desk capital and risk aligned with the project configuration)
- **The desk's settings disagreed with the launcher.** `nse_desk/config.py` defaulted to Rs 10,00,000 capital and 0.50% risk while `setup_and_run.py` wrote `INITIAL_CAPITAL_INR=10000000.00` and `MAX_RISK_PER_TRADE_PCT=1.0`, and pydantic-settings mapped neither name to the desk's fields. The desk could therefore run on a different virtual account than the configuration reported.
- **Fixed:** defaults are now Rs 1,00,00,000 and 1.00%; `INITIAL_CAPITAL` and `BASE_RISK_PER_TRADE_PCT` are the canonical names, with `INITIAL_CAPITAL_INR` and `MAX_RISK_PER_TRADE_PCT` accepted as aliases. `.env.example`, the launcher and three new configuration tests follow.
- **Effect on sizing:** the per-trade risk budget moves from Rs 5,000 to Rs 1,00,000. Note that the 15% notional cap now binds before the risk budget for any stop tighter than ~6.7%, so intraday trades size off notional rather than off the 1% budget. See `AUDIT_v7.1.11.md`.
- **Tests corrected for the new budget** (they encoded Rs 10,00,000 / 0.50%): the replay sample now fills all five products instead of refusing the NIFTY spread, and the "budget too small" fixture needed a stop wider than the new Rs 1,00,000 per-unit budget to still test the refusal.
- **`manifest.json` stamp** brought to v7.1.11; the drift test in `test_v7_20_android_packaging.py` had caught it.

## v7.1.10 (Android packaging: standalone APK, CORS, version stamps)
- **CORS added** (`app/main.py`). A bundled WebView loads the dashboard from `capacitor://localhost`, so every `/api/...` call is cross-origin and needs a preflight. `CORSMiddleware` now allows `capacitor://localhost`, `http://localhost` and `https://localhost`, with `X-Admin-Token` and the webhook headers, and `CORS_ALLOW_ORIGINS` overrides the list. Credentials stay off: auth is a header, not a cookie.
- **The frontend resolves an API base** (`apiBase()` in `index.html`). Served by FastAPI the base is empty and relative paths work as before; bundled into an APK it falls back to `http://127.0.0.1:8000`. `window.__NODE709_API_BASE` or `localStorage['node709_api_base']` override it without a rebuild. Both the first request and the retry after a 401 go through the resolved base.
- **Standalone is now the APK default.** `capacitor.config.ts` only sets `server.url` when `CAPACITOR_SERVER_URL` is non-empty; `build_apk.sh` defaults it to empty. Unset, the dashboard ships inside the APK and opens instantly; set, the WebView loads that URL as before.
- **Version stamps fixed and test-enforced.** `android-apk/package.json`, the workflow name and artifact, `manifest.json` and the APK guide all said v7.0.9 while the application was at v7.1.9. They now track `app/version.py`, and `tests/test_v7_20_android_packaging.py` fails if they drift again.
- **Tests:** 10 new in `tests/test_v7_20_android_packaging.py` covering the preflight, the API-base resolution, the opt-in server block and the stamps.

## v7.1.9 (engine_v2: the strategy gate, and the day rolling on ticks)
The last two items from the engine review. Both decide what the desk believes it has lost.

- **The strategy gate now sees the position the desk actually paid for.** The query summed `completed_trades.net_pnl_paise`, which is gross less EXIT charges only — entry charges live on the position and were never subtracted — and it measured risk as `MAX(risk_per_unit x leg_qty)`, one partial leg rather than the whole position. A strategy whose trades each grossed +1R but cost more than that to enter kept its live slot. The gate now joins `open_positions`, subtracts `entry_charges_paise` once per position and uses `initial_qty x initial_risk_per_unit_paise`.
- **The session rolls before a tick or a square-off, not only before a signal.** `_roll_session()` ran only inside `submit_signal`, so an overnight position exiting at 09:15 on a new day booked against yesterday's equity anchor and added to yesterday's losing streak — a first-of-day stop-out could trip the breaker with yesterday's count. `process_tick` and `force_square_off` now roll first.
- **Tests:** 324 pass (4 new in `tests/test_v7_17_gate_and_rollover.py`). Three of the four fail against v7.1.8; the fourth pins the stored data the gate reads.

## v7.1.8 (engine_v2: five risk-control defects)
Reported against v7.1.7 and confirmed in the code. All five are in `nse_desk/engine_v2.py`, the engine that handles webhook signals — the path the earlier review did not cover.

- **The losing-streak breaker never released.** `consecutive_sl_count` was incremented on a stop-loss and reset only by a winning trade, which could never arrive because entries were blocked. Three stop-losses halted the desk permanently. New `_roll_session()` resets the streak and the day anchor at the first signal of a new session.
- **The "daily" loss limit was not daily.** `day_start_equity_paise` was read but never written anywhere, so the 2% was measured against the original capital forever. The session roll now sets it to the current equity.
- **R multiples collapsed after a partial profit.** Risk was recomputed from the *current* stop, and TP1 moves the stop to breakeven, so a breakeven exit recorded 0R. `open_positions.initial_risk_per_unit_paise` now stores the risk measured at entry, and R divides by that.
- **The strategy gate ignored entry charges.** R was computed from gross less exit charges only. Entry charges are now allocated per unit, so a strategy's recorded results no longer flatter it.
- **Wrong-side stops were accepted.** `abs(entry - stop)` hid a LONG whose stop sat above entry: the position opened and the next tick closed it at a loss. Such signals are now refused with an audited `SIGNAL_REJECTED / WRONG_SIDE_STOP`.
- **Schema:** new `engine_state` table (created by `CREATE TABLE IF NOT EXISTS`, so no migration) and one added column on `open_positions`, applied to existing databases by an idempotent `PRAGMA table_info` + `ALTER TABLE` step in `nse_desk/db.py`.
- **Tests:** 320 pass (5 new in `tests/test_v7_16_engine_breaker.py`). Each of the five fails against v7.1.7 and passes here.

## v7.1.7 (screener package adopted; band, news and alpha share one rule set)
- **Package added.** `screener/` holds `BandScreener`, `AlphaMomentumScreener`, `NewsScreener` and `ScreenerPipeline`, plus `adapters.py` that builds their snapshots from the desk's candles via `build_market_bar_context` — so the screeners read the same numbers as the strategies and the backtester.
- **Band screening replaced.** `band_screener.scan_3_to_6_pct_movers` now delegates to `screener.BandScreener` and keeps its signature and `BandMover` return type, so the scanner, the notifier and the endpoints are untouched. **Behaviour change:** the shared rule also requires relative volume >= 1.2 and the price on the correct side of VWAP. A mover on average volume, or a gap that is already through VWAP, no longer alerts.
- **News scoring replaced.** `news_stock_scanner.score_headline_for_stocks` decides its bias through the package's matcher. **Bug fixed:** matching was substring-based, so `"beat"` inside `"beaten down"` scored a falling stock as BULLISH. Matching is now whole-word.
- **Alpha screener added.** Excess return over a benchmark (>= 1.5pp), relative volume >= 1.5, ADX >= 22, above VWAP, ranked by score. The desk had no relative-strength screener.
- **Endpoints:** `GET /api/v7/screener/alpha` and `GET /api/v7/screener/pipeline` (band + alpha + news in one pass).
- **Adapter units:** the band/alpha snapshot `volume` is the last bar's volume against the per-bar 20-bar average, matching what `rvol` means. Using cumulative session volume against a per-bar average inflated relative volume about 24x.
- **Tests:** 315 pass (16 new in `tests/test_v7_15_screener_package.py`). Two shipped fixtures had to gain a volume spike on their moving bar, because constant volume no longer passes the gate — which is the point of the gate.

## v7.1.6 (strategy library replaces the hand-written set; 22 strategies)
- **Library adopted.** `strategies/` now hosts the imported strategy library (`base.py`, `library.py`, `intraday_champions.py`, `intraday_momentum.py`, `swing_trend.py`, `options_and_mr.py`): 19 strategies that each return a `Signal` with their own entry, stop and target. Six keep the ids the desk already traded (`LIB_ID_MAP`), so trade history, cluster caps and the decision log line up.
- **Index options kept.** `INDEX_ORB_CE_OPTION`, `INDEX_ORB_PE_OPTION` and `VWAP_MOMENTUM_OPTION` have no library equivalent and stay registered: **22 strategies** in total.
- **Retired:** the ten strategies with no library counterpart (ALPHA_I_LEADERSHIP, CLEAN_BLOCK_ABSORPTION, EMA_STACK_CONTINUATION, HIGH_RVOL_EXPANSION, RSI_RANGE_BREAKOUT, SWING_20EMA_TREND, SWING_BREAKOUT_RETEST, SWING_LOW_VOL_ACCUM, SWING_SECTOR_ROTATION, VWAP_BAND_BOUNCE) and the sixteen superseded modules.
- **Adapter.** `strategies_registry.to_market_context` converts the desk's bar for a library strategy and declines when a required input is missing, so a bar without a dispersion window produces no signal instead of a false one. `scan_all_19_strategies` now carries the strategy's own `entry_price`/`stop_loss`/`target_price`, and `strategy_desk` uses them rather than the generic 1.25x ATR plan.
- **New bar inputs.** `build_market_bar_context` now computes `ema_9`, `sma_50`, Bollinger bands (20, 2) and `avg_volume_20`, degrading over the window that exists so an early-session bar still produces a usable context. `iv_rank` stays at the neutral 50 because there is no implied-volatility feed: the two volatility-regime strategies therefore never fire, which is the correct failure.
- **The two "options" strategies in the library price off the underlying's spot** (`entry = close`, `stop = close + n x ATR`). They are registered on the equity book, not the options book — sending them down the options path would size a stock price as a premium.
- **Pine Script scanner** updated to live ids: two of its seven ids no longer existed and would have been rejected as unknown.
- **Tests:** 299 pass (18 new in `tests/test_v7_14_strategy_library.py`). Several shipped tests encoded the old registry's premises (a file per strategy, a side returned even when a strategy did not fire, counts of 19); they were updated to the new contract rather than skipped.

## v7.1.5 (2026-12-22)
- **Fixed in this build:** `app/version.py` had dropped `APP_VERSION` and `SEMVER`, which
  `main`, `strategies_registry`, `ultimate_runtime`, `vision_2050_engine` and
  `assistant_tool_router` import. The application could not start (`ImportError: cannot
  import name 'APP_VERSION' from 'version'`) and 80 of 166 tests errored during collection.
  Both constants are now derived from `__version__`, so the standardisation stands and the
  imports resolve. `py_compile` cannot catch this: it parses syntax and never resolves an
  import. The suite (281 tests) is the check that does.
- **Fixed in this build:** `test_docker_healthcheck_uses_python_not_curl_and_dockerignore_exists`
  required `app/.dockerignore`, which this release removed in favour of the root file. The
  test now accepts either location and still requires one to exist.
- **Fixed in this build:** `README.md` still declared v7.1.4; the shipped test asserts the
  README carries the current version.
- Regenerated full archive from v7.1.4 baseline.
- Removed duplicate `app/.dockerignore` (canonical `.dockerignore` kept at repository root).
- Standardized `app/version.py` (`__version__ = "7.1.5"`, `RELEASE_NAME`, `BUILD_DATE`).
- Verified Python syntax compilation across all modules (`py_compile`).


## v7.1.4 (operator controls, EMA warmup floor)
- **Audited resets (C1 / L2):** `reset_kill_switch()` and `clear_strategy_pause()` existed as methods with no endpoint, so a latched halt could only be cleared by editing state. Added `POST /api/v5/risk/reset-kill-switch` and `POST /api/v5/risk/strategies/{id}/unpause`, both admin-token protected, both requiring a written reason, both written to `system_audit_events` before returning.
- **NSE desk:** `POST /risk/reset-profit-lock` (webhook secret) clears the intraday floor, and `GET /risk/state` reports the guard, cluster occupancy and calendar state.
- **EMA warmup (M1):** `evaluate_daily_regime` now requires 60 daily bars rather than 50, as the review specified. The shipped fixture in `test_engine_v2` carried 55 bars and was raised to 70.
- **Tests:** 281 pass (12 new in `tests/test_v7_13_operator_controls.py`, including a walk-forward harness check).

## v7.1.3 (all 19 strategies wired into the live desk)
- **The desk now runs all 19 strategies.** Before this, the 19 registered strategies were reachable only from the manual `/api/v7/ultimate/evaluate` endpoint, the backtester and the sweep pipeline; the desk's own feed loop evaluated none of them, and `nse_desk/strategies_eq.py` held three scanners that nothing called. New `nse_desk/strategy_desk.py` builds a `MarketBarContext` per symbol from the live feed using the same builder as the backtester, asks every registered strategy, turns each verdict into a plan with the shared trade-plan builders, and places the survivors through `record_paper_order`.
- **Gating:** per-cluster cap (`max_open_per_cluster`, default 2), per-cycle cap (`max_new_signals_per_cycle`, default 3), the existing per-symbol and per-sector concentration caps, the daily trade limit, the risk guard and the sizing caps. De-duplicated per (strategy, symbol, bar), so a re-run of the same bar cannot double up.
- **Products:** INTRADAY bucket → `INTRADAY_EQ`; SWING bucket → new `DELIVERY_EQ` product with delivery charges (STT 0.1% both legs, stamp duty 0.015% on the buy) and no end-of-day square-off; OPTIONS bucket → `MONTHLY_SWING_OPT`, and only when an option premium is supplied, otherwise the trigger is recorded as `MISSING_MARKET_OPTION_QUOTE`.
- **Index symbols** are refused for equity strategies (`INDEX_SPOT_SKIPPED_USE_DERIVATIVE_BRANCH`); indicator-only feed symbols such as `INDIA_VIX` are never scanned.
- **Audit trail:** new `strategy_bar_decisions` table records every trigger — executed or skipped — with the reason, exposed at `GET /strategies/decisions`.
- **Endpoints:** `POST /runs/strategies` (secret-protected) runs a cycle on demand; `GET /strategies` lists the 19 with their bucket and cluster.
- **Schedule:** a 5-minute interval job inside 09:30–14:45 on trading days, switchable with `STRATEGY_SCAN_ENABLED` and `STRATEGY_SCAN_INTERVAL_MINUTES`. The desk prints how many strategies are wired at startup.
- **Tests:** 269 tests pass (20 new in `tests/test_v7_12_all_strategies_wired.py`).

## v7.1.2 (2026 calendar fix, 2027 calendar safety, release hygiene)
- **2026 calendar completed:** the set was missing 15-Jan-2026, added by NSE addendum NSE/CMTR/72260 (12 January 2026, Municipal Corporation Election, Maharashtra). The set now matches NSE circular NSE/CMTR/71775 plus that addendum: 16 weekday closures.
- **2027 calendar:** NSE had **not published** its 2027 trading-holiday list as of 22 December 2026, and the festival dates cannot be derived. The desk therefore keeps failing closed for 2027 by default, with an explicit opt-in (`ALLOW_PROVISIONAL_CALENDAR=true`) that trades a provisional floor of fixed-date holidays only — 26 January, 26 March (Good Friday) and 14 April. The desk prints the calendar state at startup and `calendar_status()` names the missing dates.
- **Expiry maths:** `get_nse_monthly_expiry` and `is_physical_delivery_cutoff` now read the per-year calendar via `holidays_for_year()`, so 2027 expiries roll over the dates that are known.
- **Release hygiene:** removed a `lifecycle_state.json` carrying five synthetic OPEN positions, and the three empty seed databases, from the package. Runtime state is excluded by both `.gitignore` files and by the documented packaging command. Tests now write their lifecycle state to a temporary path, so running the suite cannot dirty the working tree again.
- **Tests:** 249 tests pass (13 new in `tests/test_v7_11_2_calendar_and_release.py`).

## v7.1.1 (trading-logic corrections)
Fixes from the independent trading-logic review of v7.1.0. Full detail, with finding ids and
the test that proves each one, is in `app/CORRECTIONS_v7.1.1.md`. No strategy threshold,
keyword list or universe was changed.

- **Losing-streak breaker (C1/C2):** halts the session, not the desk. `roll_day()` clears it; `reset_kill_switch()` clears a latched drawdown halt. The backtest reports `sessions_halted` and `halted_fraction`.
- **Square-off price (C3):** end-of-day close uses the last traded price; a position with no price stays open and is reported, instead of being booked at its entry price.
- **Position sizing (C4/H3/H7/H8):** one sizing path with a minimum stop distance and a notional cap; option size derived from stop distance; the risk budget is enforced instead of overridden by `max(1, …)`; risk is sized on current equity and steps down with drawdown.
- **Profit lock (C5):** the intraday peak and floor reset with the session; `state()` gives read-only callers a non-mutating view.
- **One source of truth:** `app/risk_limits.py` for every limit, `nse_desk/guards.NSE_HOLIDAYS` for the calendar, one lot-size table, one charge model.
- **Strategy layer (H1/H2):** the scanner endpoint requires real indicators and no longer auto-opens; strategies are grouped into trigger clusters and exposure is capped per symbol across clusters; `cluster_leaderboard()` reports P&L per cluster.
- **Exits (H6):** virtual accounts fill gap-throughs at the open via `execution_simulator`.
- **Data and measurement (M1–M10):** regime filter requires 50 bars and fails closed; rotation relative volume and ATR use the conventional basis; news matching is whole-word; rotation job runs 09:30–14:45 on trading days; expiry rolls forward; uncovered calendar years fail closed; sector resolved server-side; "Sharpe" reported as the t-statistic it is; R multiples use actual risk.
- **Tests (L4):** 236 tests pass, up from a suite that did not pass as documented. Added `tests/test_v7_11_1_corrections.py` (42 regression tests, each failing against v7.1.0).

## v7.1.0 (rotation pipeline hardening, paper-only secret enforcement & isolated replay)
- **Rotation input adapter:** Normalizes live feed lists/dictionaries and DataFrames; maps Yahoo Unix timestamps to IST; sorts/deduplicates candles; derives session VWAP, Wilder-style ATR14, and relative volume from available OHLCV. Missing indicator history remains unavailable and signals fail closed.
- **Scheduler timestamp fix:** Removed the scheduler's behaviour of assigning one current timestamp to every historical candle and removed the 12-bar truncation that prevented adequate indicator history.
- **FX override:** Forwards the USD/INR percentage-change override into sector detection and returns it in the cycle result.
- **Webhook secret hardening:** Removed the shipped default secret from NSE Desk settings and Pine Script. The desk rejects webhook execution unless `TRADINGVIEW_WEBHOOK_SECRET` is configured with at least 32 characters. A placeholder is provided in `.env.example`; replace it with a unique random secret.
- **Replay isolation:** `/runs/replay` now uses a temporary in-memory SQLite database and cannot delete or contaminate records in the configured paper-trading database.
- **Dependency:** Added pinned `pandas==2.2.3` to the standalone NSE Desk requirements.
- **Test corrections:** Updated the virtual-account P&L assertion to include both entry and exit charges; fixed the scanner validation test to await the async endpoint and provide a valid timestamped HMAC request. Added three rotation hardening tests.
- **Validation:** 194 tests passed, 1 skipped in the audit run. The audit container lacked the real `feedparser` and APScheduler packages; temporary no-op import shims were used only to run tests that do not exercise those integrations. Install the pinned `app/requirements.txt` dependencies before deployment.

## v7.0.9 (Docker healthcheck, version sync, Decimal rotation bridge, input validation & automation)
- **Single-Source Version (`app/version.py`):** Added `APP_VERSION = "v7.0.9"` and wired `STRATEGY_VERSION` in `strategies_registry.py` and `FastAPI(..., version=SEMVER)` in `main.py` to it so trade records, API metadata, changelog, and README cannot drift.
- **Docker Health Check & `.dockerignore`:** Added public `GET /health` route in `main.py`, switched `app/Dockerfile` and `app/docker-compose.yml` health checks to Python's `urllib.request` (no `curl` needed in `python:3.12-slim`), and added `.dockerignore` excluding `.env`, `*.db`, `data/`, and `__pycache__/`.
- **Input Validation (`ScannerRunReq`):** Validated `india_vix` and `nifty_drawdown_pct` in `POST /api/v5/scanner/run-now` with finite non-negative `Decimal` parsing, returning HTTP `400` instead of `500` on malformed strings.
- **Decimal Money Path (`nse_desk/rotation_bridge.py`):** Kept `entry_price`, `stop_loss`, `target_price`, and `brent_crude_pct` on `Decimal` / string paths instead of `float(...)`, and updated `SignalOrderReq` in `nse_desk/desk_main.py` to `Decimal`.
- **Automation & Screener Auto-Execution:** Added `auto_premarket_tg_poller.py`, `screener_auto_paper_executor.py`, `squareoff_executor.py`, and `nse_desk_extras_router.py` in `PAPER_ONLY` mode.
- **DONE (Pre-Exposure Hardening Backlog):** Per-IP/token rate limiting on public routes; HMAC-SHA256 timestamped signatures + replay window on `POST /api/v5/webhooks/tradingview` (currently shared secret only); moving admin token out of browser `sessionStorage` into `HttpOnly; Secure; SameSite=Strict` cookies before any non-localhost exposure.

## v7.0.8-wired (merged Telegram screener & 19-strategy alerts)
- Ported `notify_band_screener_hits`, `notify_strategy_bar_hits`, `?notify=true` on `/api/v7/screener/bullish-3-to-6` and `/api/v7/screener/bearish-3-to-6`, `notify_telegram` on `POST /api/v5/strategies/scan-bar` (preserving `scan_validation.py` checks), and `POST /api/v5/telegram/test` onto `v7.0.8`.

## v7.0.8 (unreleased, dashboard for options analysis)
- Strategy builder shows the chance of profit (labelled as a model estimate) and a price-basis card. Non-chain prices are flagged in red with a warning note.
- Expiry payoff table below the payoff chart, net of charges, with gains and losses coloured.
- OI and IV profile panel. It loads the real-snapshot endpoints and shows "no real chain snapshot" when none exists. IV percentile is not shown.
- The PCR and max-pain card shows its data source, so synthetic or sample chain values are no longer shown without a label.
- Security: every value inserted into the page from the API is HTML-escaped. Earlier code inserted some values without escaping.
- Tests: `tests/test_v7_8_dashboard.py` (7 tests). Checks the page structure, that no raw `fetch` bypasses the admin-token helper, label coverage, and rendering through node (skipped where node is not installed).
- DONE: browser-level testing; mobile layout check; the payoff chart still has no legend or axis labels.

## v7.0.7 (unreleased, Sensibull-style options analysis)
- Probability of profit (`sensibull_features.probability_of_profit`): share of the risk-neutral lognormal distribution at expiry where the position is profitable after charges. Uses average leg IV and zero drift, and is labelled as a model estimate. Returned by `POST /api/v5/options/strategy-builder/analyze`.
- Expiry payoff table at −5% to +5% spot moves, net of charges (`payoff_table`). Returned by the analyze endpoint.
- OI profile (`GET /api/v5/options/chain/{underlying}/oi-profile`): per-strike OI and change in OI, support by put OI, resistance by call OI, PCR and max pain. Uses only a real snapshot.
- IV profile (`GET /api/v5/options/chain/{underlying}/iv-profile?spot=`): ATM IV, OTM put minus OTM call IV skew, and per-strike IV. IV percentile is not computed (it needs stored history). Uses only a real snapshot.
- Five more presets: BULL_PUT_SPREAD, BEAR_CALL_SPREAD, LONG_STRANGLE, SHORT_STRANGLE, IRON_BUTTERFLY.
- Pricing honesty fix: when no chain quote exists, preset premiums were made up by a fixed linear formula. They are now Black-Scholes model prices, labelled `BSM_MODEL`. Each leg has a `premium_source`, and each summary has a `pricing_basis` (`CHAIN`, `SAMPLE_CHAIN`, `BSM_MODEL`, `USER_INPUT`, or `MIXED`).
- Sample chain: premiums taken from `sample_nifty_option_chain.csv` are labelled `SAMPLE_CHAIN`, not presented as market data. The analyze endpoint uses a real `angel_one_*` snapshot when one exists.
- Tests: `tests/test_v7_7_sensibull_features.py` (18 tests). Covers put-call parity, price labels, preset structure, POP ordering and limits, payoff consistency with the analysis curve, OI and IV profiles, and the 404 without a real snapshot.
- DONE: IV percentile (needs stored history); a dashboard view for the new fields (the API returns them, the frontend does not display them yet); probability of profit uses one IV for all legs, with no smile; no live data.

## v7.0.6 (unreleased, strategy wiring and input validation)
- Baseline: the 19 strategies run from their class implementations in `strategies/`. Registry evaluators delegate to those classes. The source tree was checked against the previous inline evaluators on 4,000 seeded market contexts: identical signals for all 19 strategies.
- Registry records each strategy's `module_path`. New `GET /api/v5/strategies/{strategy_id}/code` returns the strategy's source (admin token required).
- New `POST /api/v5/strategies/scan-bar` input validation (`scan_validation.py`): at most 500 candles; each candle needs an ISO timestamp with an offset, strictly increasing; positive finite OHLC values with consistent low/high; non-negative integer volume; symbol format `[A-Z0-9&-]{1,20}`; breadth ratio between 0.10 and 10. Invalid input returns 400 `INVALID_SCAN_INPUT`. Previously there were no limits, and malformed values could produce errors or unbounded work.
- Version: `7.0.6` (app) and `v7.0.6` (`STRATEGY_VERSION`, stored with each trade record).
- Tests: `tests/test_v7_6_scan_validation.py`.
- DONE: request-size limits at the HTTP layer; rate limiting; the option strategies only fire on index symbols by design, so they return no signals for stocks.

## v7.0.5 (unreleased, security hardening)
- Admin-token authentication on every API route (`require_admin_token`, `X-Admin-Token` header, constant-time comparison). Public exceptions are the dashboard files and the TradingView webhook, which keeps its own secret. Previously state-changing routes such as trade open, lifecycle transition, scanner run and CSV upload had no authentication.
- The server refuses to start without `PAPER_ADMIN_TOKEN` (at least 24 characters, not a default value). Missing or wrong tokens get 401, and a missing server-side token gets 503.
- `setup_and_run.py` generates `PAPER_ADMIN_TOKEN` in `.env`. `.env.example` documents it.
- Dashboard: all API calls go through `apiFetch`, which sends the token from sessionStorage and prompts once on 401.
- CSV upload: 2 MB cap (413), and the file is validated in a staging file before it replaces the current chain (400 on parse failure, original kept).
- README: local bind is now 127.0.0.1 by default. Do not expose the port to the internet.
- Tests: `tests/test_v7_4_app_wiring.py` gained auth and upload-limit tests. Stubs for FastAPI in existing tests now include `Depends` and `Request`.
- DONE: rate limiting; input validation for decimal fields (malformed prices can return 500); a full dependency audit; FastAPI TestClient tests (FastAPI cannot be installed in this sandbox, so routes are tested by calling them directly).

## v7.0.4 (unreleased, app wiring)
- Lifecycle and risk state now load at startup (`_load_lifecycle_state`) and save at shutdown and after every change: trade open, manual transition, and equity exit (`_persist_lifecycle`). State file: `LIFECYCLE_STATE_PATH`, default `./data/lifecycle_state.json`.
- Equity exit route (`/api/v5/paper-trades/equity/exit`) routes tracked trades through the lifecycle manager. Previously it bypassed sector release, so exposure stayed reserved after an exit. Untracked trades keep the legacy path.
- Tests: `tests/test_v7_4_app_wiring.py` loads the app with stubbed FastAPI, so it runs without FastAPI installed. It covers the exit route and the startup restore.
- DONE: TestClient-level API tests (need FastAPI installed); Dhan adapter; live broker validation; the phase 4 items (confidence calibration, dashboard, security review, Windows installer).

## v7.0.3 (unreleased, phase 3: market data and backtesting)
- Removed the invented token generator. `build_nifty200_token_map` now requires a broker instrument master and raises on any missing or ambiguous symbol (`instrument_master.py`). No tokens are generated.
- New `candle_builder.py`: interval candles anchored to 09:15 IST, closed at each boundary. Bar volume is the increase in cumulative day volume, not the day total. Ticks outside the session, out-of-order ticks and volume regressions are rejected and counted. Previously the websocket feed kept one candle for the whole session.
- Websocket price units: JSON integers are paise, strings/floats/Decimals are rupees, and `ltp_in_paise` overrides both. The old rule divided any integer above 50,000 by 100. ASSUMPTION: the paise convention still needs checking against a recorded live packet.
- Opening range now covers bars before 09:30 IST instead of the first three bars, which only held for 5-minute bars.
- New `backtest_engine.py`: intraday equity backtest with no look-ahead (decisions use bars up to the current one, entries at the next open), stop/target/gap exits from `execution_simulator`, costs from `compute_nse_tca`, sizing and sector/gross/kill-switch limits from the risk engine, and a data-source label on every report. Metrics include net P&L, win rate, profit factor, expectancy, average R, drawdown, recovery factor, trade-level Sharpe and Sortino, and streaks. Also includes chronological walk-forward stability folds and a seeded bootstrap.
- Stop placement (1.5 × ATR) and a fixed NORMAL regime are assumptions of the backtest, not validated rules.
- Tests: `tests/test_v7_3_data_backtest.py` (27 tests). Two existing tests were updated because they encoded the old defects (token fixture and one-candle-per-session behaviour).
- DONE: Dhan adapter; live Angel One authentication and subscription testing (needs credentials); verification against a real scrip master; historical NIFTY 200 data; corporate actions; survivorship-bias controls; out-of-sample validation with a fixed holdout; options replay still uses fixed half-spread bid/ask.

## v7.0.2 (unreleased, phase 2: risk and lifecycle)
- Fixed sector ledger mismatch: `PortfolioStabilizer` now has one ledger (`sector_notional`; `_sector_notional` is an alias). Previously the lifecycle release and restart paths wrote to a name the stabilizer did not use, so sector exposure was never released.
- Equity trades release sector exposure in proportion to each exit and in full on final close. Options never reserve or release sector exposure.
- Strategy outcomes are recorded once per trade, at final close. Realized P&L is applied per exit chunk. Previously each partial exit counted as a separate win or loss.
- Trade closes without explicit P&L use `cost_and_tca.compute_nse_tca` for charges. The lifecycle no longer treats gross P&L as net.
- Trade status is validated: CLOSED requires the full remaining quantity. Exit reasons such as STOP_LOSS are normalized to OPEN, PARTIAL_EXIT or CLOSED.
- Daily realized P&L resets on a new trading day (`roll_day`). The consecutive-loss streak persists.
- New peak-to-trough drawdown kill switch (8% placeholder pending sign-off) and gross exposure cap (100% of capital placeholder pending sign-off).
- Daily bucket quota counts moved into the stabilizer, so they survive serialization and restart.
- Restart recovery reconciles the sector ledger against open trades. Repair only raises the ledger, so exposure the lifecycle does not track is never removed.
- `save_state` / `load_state` write trades and risk state atomically to one JSON file. Not yet wired into app startup or shutdown.
- New `execution_simulator.py`: stop, target and gap-through fills at the bar open, same-bar stop-first conflict rule, and lot-size rounding down.
- Tests: `tests/test_v7_2_risk_lifecycle.py` (25 tests). Fifteen of them fail against the v7.0.1 code.

## v7.0.1
- Replaced the placeholder ADX in the 3–6% band screener (fixed 28.50 / 18.00) with Wilder ADX, +DI and −DI computed from real OHLC bars (`band_screener.py`, `lifecycle_and_indicators.compute_plus_minus_di_adx`).
- `RASCHKE_ADX_PULLBACK` now requires +DI > −DI in addition to ADX ≥ 25 and the EMA pullback (`strategies_registry.py`, `strategies/raschke_adx_pullback.py`). Previously it ignored direction.
- `MarketBarContext` gained `plus_di_14` / `minus_di_14` with neutral defaults of 0, so existing constructors keep working and directional strategies fail closed when DI is unavailable.
- Launcher test (`tests/test_v7_institutional_upgrade.py`) now runs against a temporary directory and no longer writes `.env`, `data/` or `backups/` into the project.
- README title corrected to v7.0.

## v6.3 (2026-12-02)
- Added `lifecycle_and_indicators.py` with complete `TradeLifecycleManager` (state transitions, partial exits, sector exposure release on exit, JSON export/restart recovery), Wilder `+DI` / `-DI` / `ADX` calculator (`compute_plus_minus_di_adx`), and realistic execution validator (`validate_realistic_execution`).
- Added `smartwebsocket_v2_feed.py` providing authenticated read-only `SmartWebSocketV2ReadOnlyFeed` session management, packet normalization, and live OHLC/volume bar accumulation.
- Added `nifty200_universe.py` with all 200 unique NSE NIFTY 200 constituents (`NIFTY_200_SYMBOLS`), sector classification (`classify_nifty200_sector`), and token map helper (`build_nifty200_token_map`).
- Wired `/api/v5/lifecycle/transition`, `/api/v5/lifecycle/state`, and atomic signal deduplication tracking into `app/main.py`.

## v6.2 (2026-12-02)
- Aligned `README.md` version title with archive release (`v6.2`) and added `CHANGELOG.md`.
- Added `data_feeds/historical_90d_fetcher.py` to normalize real Angel One SmartAPI historical candle/option CSV dumps with explicit `data_source` provenance (`REAL_ANGEL_ONE_HIST` vs. `SAMPLE_CSV`) rather than treating sample rows as real 90-day history.
- Kept `_DefaultNoOpSmartClient()` as the safe default in `app/main.py` when `PAPER_ONLY=true` and no live SmartAPI credentials are configured.

## v6.1 (2026-12-02)
- Wired `close_equity_position` into `POST /api/v5/paper-trades/equity/exit` (`app/main.py`) so equity stop-loss/target/EOD exits update `PortfolioStabilizer` consecutive losses and kill-switch state (`tests/test_equity_exit_kill_switch_api.py`).
- Rewrote `tests/test_webhook_rejections.py` using FastAPI `TestClient` to exercise `401`, `409`, and `429` responses on `POST /api/v5/webhooks/tradingview` when FastAPI/httpx are installed.
- Documented verification of `OPTIONS_SELL_STT_RATE = 0.0015` (0.15%) against NSE Circular Ref. No. 02/2026 (`NSE/FATAX/73524`, effective April 1, 2026).

## v6.0 (2026-12-02)
- Deduplicated all 19 strategy modules under `strategies/` and restricted `INDEX_ORB_CE_OPTION`, `INDEX_ORB_PE_OPTION`, and `VWAP_MOMENTUM_OPTION` to index symbols (`NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`).
- Added `premarket_sentiment.py` and `equity_exit_hook.py`, plus `.python-version`, `.env.example`, `Dockerfile`, `.github/workflows/ci.yml`, and `pinescript/nifty200_paper_scanner_v5_4.pine`.

## v5.9 (2026-12-02)
- Added `extra_strategies.py` (`VWAP_STDDEV_FADE`, `BEARISH_BREAKDOWN_SHORT`, `StrategyThresholds`) and wired `scan_all_with_extended` (`smartapi_scanner.py`) and `GET /api/v5/strategies/extended` (`app/main.py`).


## 7.1.11 — 2026-12-23

- Fixed NSE Desk capital/risk configuration drift: default virtual capital is now ₹1 crore and base risk is 1.0%.
- Added canonical `INITIAL_CAPITAL` / `BASE_RISK_PER_TRADE_PCT` settings and backward-compatible aliases for the launcher's previous variable names.
- Aligned `.env.example` with `DATABASE_URL`, capital and risk settings used by the NSE Desk.
- Added three regression tests covering defaults, canonical variables and legacy aliases.
