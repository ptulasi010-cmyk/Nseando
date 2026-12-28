# Node709 v7.1.1 — trading-logic corrections

This release applies the fixes from the independent trading-logic review of v7.1.0. Every
change is in the decision, sizing, risk or accounting path; no strategy threshold, keyword
list or universe was changed, because those are trading decisions for the owner.

**Verification:** 236 tests pass (194 existing + 42 new regression tests in
`tests/test_v7_11_1_corrections.py`), and `audit_codebase_guardrails('.')` returns `[]`.
Each regression test fails against v7.1.0.

Finding ids match the review report.

## Critical

| ID | Defect in v7.1.0 | Fix |
|----|------------------|-----|
| C1 | Three consecutive losses halted the desk permanently: only a winning trade reset the counter, and no entry was allowed while halted. The state was also persisted across restarts. | `risk_engine.PortfolioLedger` (renamed from `PortfolioStabilizer`, aliased) records the session in `streak_halt_day`; `kill_switch_triggered` is true only for that session, so `roll_day()` clears it. Added `kill_switch_reason()`, `halt_manually()` and `reset_kill_switch()`. |
| C2 | The backtest inherited C1: it stopped entering after three losses and still reported the whole period. | Same session-scoped halt, plus `sessions`, `sessions_halted` and `halted_fraction` in every backtest report. |
| C3 | `job_eod_lifecycle_check` closed every open intraday position at `p.entry_price`, forcing gross P&L to zero and feeding a fabricated loss into the strategy gate. It also ran at 15:15. | New `last_traded_price()` reads the feed quote, then the last candle close. Positions with no price stay OPEN and are reported by Telegram. Job moved to 15:29, reason string `EOD_SQUAREOFF_1529`. |
| C4 | `compute_position_qty` had no notional cap and no minimum stop distance: a 0.25% stop sized 4× capital into one position, and `engine_v2` allowed five of them. | Function now applies a minimum stop distance (`MIN_STOP_DISTANCE_PCT`) and a notional cap (`max_notional_inr` / `max_notional_pct`). `engine_v2.submit_signal` also computes remaining gross-exposure room and passes it as the cap. |
| C5 | `PortfolioStabilizer.evaluate` kept `mtm_peak` across sessions, so after any day above +1.5% the next session started halted. | `evaluate(..., session_date=...)` resets the peak and floor when the session changes. Added `state()` for read-only callers; the dashboard now uses it, so rendering no longer advances risk state. |

## High

| ID | Defect in v7.1.0 | Fix |
|----|------------------|-----|
| H1 | `POST /api/v7/ultimate/evaluate` filled missing indicators with bullish constants (ltp 1015, adx 28, rvol 2.10) and defaulted `auto_open_paper=True`, so an empty body fired 9 of 19 strategies on invented data. | New `BarContextReq` model: every indicator required, `extra="forbid"`, `auto_open_paper=False`. |
| H2 | Nine strategies fired on one bar; each got its own ₹5,00,000 account with no portfolio-level cap. | `strategies_registry.STRATEGY_CLUSTERS` + `cluster_of()`; `UltimatePaperRuntime.max_positions_per_symbol` (default 2) with reason `SYMBOL_EXPOSURE_CAP`; plans carry `cluster`; new `cluster_leaderboard()`. |
| H3 | Option sizing used `cash × risk_pct × 10` and sized from premium notional, not stop distance. | Sized from `abs(premium − stop premium)` per lot with the configured risk percentage; the ×10 is gone. |
| H4 | `NSE_LOT_SIZES` lacked FINNIFTY/MIDCPNIFTY/SENSEX, so `desk_main` traded them at a guessed 250 units. | One canonical table (FINNIFTY 65, MIDCPNIFTY 120, plus stock lots) and `resolve_lot_size()` returning `None` for unknown symbols; `record_paper_order` refuses with `UNKNOWN_LOT_SIZE`. `strategy_trade_plan.LOT_SIZES` now imports the same table. |
| H5 | `calc_nse_charges_decimal` applied 0.0625% option STT (pre-Oct-2024) while `cost_calculator` used 0.15% (correct from 1 April 2026). | The desk function delegates to `cost_calculator.calculate_leg_charges`; spreads are charged as two orders. |
| H6 | Virtual accounts filled stops at the stop price with no bar open, so gaps were invisible. | `evaluate_exits_on_bar` takes `open_price` and routes fills through `execution_simulator.evaluate_bar_exit` (gap fill at the open, stop-first on same-bar conflict). Without an open price it falls back to level fills and says so. `ultimate_runtime` passes `bar.open_price`. |
| H7 | `qty = max(1, risk_budget // risk_per_unit)` guaranteed a fill even when one share exceeded the budget. | Returns `SKIPPED` with `RISK_BUDGET_TOO_SMALL`. |
| H8 | Sizing used `settings.initial_capital` / `CAPITAL_INR`, never current equity. | `desk_main` sizes on `current_equity_inr()` (capital + realized P&L); `compute_position_sizing` takes `current_equity` and `drawdown_pct` and steps risk down (1.00/0.50/0.25). |
| H9 | Three daily loss limits (3.00%, 2%, 2%) and three streak treatments. | New `app/risk_limits.py` is the single source; `risk_engine`, `nse_desk/guards` and `nse_desk/stabilizer` all import it. |

## Medium

| ID | Defect in v7.1.0 | Fix |
|----|------------------|-----|
| M1 | `evaluate_daily_regime` computed EMA50 from 20 bars and returned `aligned=True` on thin history. | Requires 50 bars; fails closed (`aligned=False`) with the reason recorded. |
| M2 | Rotation `rel_vol` compared a bar with earlier bars of the same morning; ATR restarted each session and dropped the overnight gap. | `rel_vol` compares the same bar index across sessions (falling back to the intra-session baseline when no prior session exists); ATR runs over the continuous series; the first bar's true range uses the previous session's close. Thresholds were left unchanged. |
| M3 | News matching was a substring test (`ITC` inside "switch"). | Whole-word matching with `SYMBOL_ALIASES`. Keyword lists and the inferred 1.80% crude placeholder were left unchanged (`INFERRED_CRUDE_SPIKE_PCT`, now named). |
| M4 | Rotation cron fired 09:00–14:55 although the docstring said 09:30–14:45, and ignored holidays. | Job enforces `ROTATION_WINDOW_START/END` and calls `is_trading_holiday()`. |
| M5 | `get_nse_monthly_expiry` could return a date in the past. | Optional `today` argument rolls forward to the next month. |
| M6 | Two hardcoded 2026 holiday sets; uncovered years traded as normal. | `nse_desk/guards.NSE_HOLIDAYS` is the only copy (re-exported by `stabilizer`); `is_trading_holiday` treats an uncovered year as closed and `calendar_status()` says why. |
| M7 | `SignalOrderReq.sector` defaulted to the literal `"NIFTY200"`, collapsing the 2-per-sector cap into a global cap of 2. | `normalise_sector()` resolves placeholders from `NIFTY200_SECTORS`, then `SECTOR_MAP`. |
| M8 | The reported "Sharpe" was `mean/sd × √n`, a t-statistic. | Reported as `t_stat` (old key kept) with `mean_trade_inr` and `stdev_trade_inr`. |
| M9 | `risk_amount_inr` ignored the notional cap, understating R multiples. | `SizingResult.actual_risk_inr` = quantity × risk per share; the backtest divides R by it. `risk_amount_inr` still reports the authorised budget. |
| M10 | The legacy execution validator checked the clock but not the date. | Rejects with `NON_TRADING_DAY` via `is_trading_holiday()`. |

## Low

| ID | Defect in v7.1.0 | Fix |
|----|------------------|-----|
| L1 | Two classes named `PortfolioStabilizer` with different limits. | `risk_engine.PortfolioLedger` with a `PortfolioStabilizer` alias. |
| L2 | `paused_strategies` could never be cleared. | Pause is a bounded shadow period (`STRATEGY_PAUSE_SHADOW_TRADES`), `is_strategy_paused()` expires it, `clear_strategy_pause()` resets it manually. |
| L3 | Internal callers went through the HTTP handler and needed a 32-character webhook secret. | Split `record_paper_order()` (no auth) from `submit_trade()` (auth + rate limit). Rotation and replay use the former. |
| L4 | The suite did not pass: 3 dashboard failures, 1 error, and stub modules leaked between test files. | Render harness got `navigator`/`addEventListener`; webhook test signs its requests and uses a throwaway database; `_ensure_fastapi_stub` now prefers the real packages; `tearDownModule` hooks restore `main`; sizing test updated to the new cap. |
| L5 | Strategy-history guard checked 8 entries then read 10. | One constant, `STRATEGY_PAUSE_WINDOW`. |
| L6 | Review claim: "a crude keyword alone opens shorts". | Not reproducible: `detect_movements` already requires an ORB-low break, below-VWAP and rel-vol. No behaviour change; `tests/test_v7_11_1_corrections.py` now asserts a catalyst without a price break produces no signal. |

## Operational changes to note

1. `PAPER_ONLY` is unchanged, but the NSE Desk now refuses option trades for any underlying
   not in `NSE_LOT_SIZES`. Add SENSEX (and any new contract) from the exchange contract
   master before trading it.
2. The holiday calendar covers 2026 (see the v7.1.2 section below for 2027).
3. `/runs/replay` now reports skipped samples with reasons instead of dropping them: the
   NIFTY credit-spread fixture risks ₹5,625 against a ₹5,000 budget and is correctly refused.
4. `POST /api/v7/ultimate/evaluate` requires the full indicator set and defaults
   `auto_open_paper` to false. Callers sending partial payloads now get a 422.

## v7.1.2 — calendar and release hygiene

**2026 list completed.** The shipped set was missing one date: 15 January 2026, which NSE
added by addendum NSE/CMTR/72260 on 12 January 2026 for the Municipal Corporation Election
in Maharashtra. `NSE_HOLIDAYS_2026` now matches NSE circular NSE/CMTR/71775 plus that
addendum — 16 weekday closures.

**2027 is not published, and is not guessed.** NSE's holidays page still shows only
"Holidays for the calendar year 2026" (checked 22 December 2026). Holi, Ram Navami, Mahavir
Jayanti, Id-Ul-Fitr, Bakri Id, Muharram, Ganesh Chaturthi, Dussehra, Diwali and Guru Nanak
Jayanti move with the lunar calendar and cannot be derived, so none are invented.

What the code does instead:

* 2027 stays outside `CALENDAR_YEARS`, so `is_trading_holiday` returns True (closed) and the
  desk refuses to trade — the same fail-closed behaviour as before, but now visible.
* `NSE_HOLIDAYS_2027_PROVISIONAL` holds only the three fixed-date holidays that fall on a
  weekday (26 January, 26 March, 14 April). It is used only when
  `ALLOW_PROVISIONAL_CALENDAR=true`, and `calendar_status()` says in plain words that the
  festival dates are missing and the desk may trade on them.
* The desk prints the calendar state at startup.

**To finish the job when NSE publishes the list:** replace `NSE_HOLIDAYS_2027_PROVISIONAL`
with the published dates, add `2027` to `CALENDAR_YEARS`, and drop `2027` from
`PROVISIONAL_YEARS`. The test in `tests/test_v7_11_2_calendar_and_release.py` pins the
provisional set, so it will fail until the test is updated — deliberately.

**Release hygiene.** `app/data/lifecycle_state.json` was not part of the original release: it
was written by the test run in this audit and contained five synthetic OPEN positions
(RELIANCE, INFY, SUNPHARMA, M&M, ITCHOTELS) from the webhook test payloads. It is removed,
the tests now write lifecycle state to a temporary directory, and runtime state is excluded
by both `.gitignore` files. The three bundled databases were checked: all schema-only, zero
rows, so they were removed as well — the application creates them on first run.

## v7.1.3 — all 19 strategies wired into the live desk

The 19 strategies existed but the desk never ran them: they were reachable only from
`POST /api/v7/ultimate/evaluate`, `backtest_engine` and `liquidity_sweep_pipeline`, and the
three scanners in `nse_desk/strategies_eq.py` had no callers at all.

`nse_desk/strategy_desk.py` closes that gap:

1. `build_market_bar_context()` — the backtester's own builder — turns each symbol's feed
   candles into a `MarketBarContext`, so live and simulated results come from one definition;
2. `scan_all_19_strategies()` asks every registered strategy about that bar;
3. `build_trigger()` turns a verdict into entry, stop and first target with
   `build_equity_trade_plan` / `build_index_option_trade_plan`;
4. the cycle refuses the trade if the bar was already traded, the cluster is full, the cycle
   cap is reached, or the delivery book is full;
5. everything else goes to `record_paper_order()`, which applies the risk guard, sizing caps,
   sector resolution and the daily trade limit.

Every trigger — approved or refused — is written to `strategy_bar_decisions` with its reason
(`GET /strategies/decisions`), so "why did this strategy not trade" has an answer.

**What changed in the product model.** The SWING strategies hold overnight, and the desk had
no delivery product: charging them as intraday understated STT fourfold on the buy leg and
priced a square-off they do not have. `DELIVERY_EQ` and an `EQ_DELIVERY` charge segment now
exist, and the end-of-day job closes only `INTRADAY_EQ`.

**What is deliberately still refused.** Index spot (no such instrument here), option
strategies without a premium feed, and indicator-only symbols such as `INDIA_VIX`.

## v7.1.4 — operator controls

The risk controls were right but unreachable. `reset_kill_switch()` and
`clear_strategy_pause()` existed as Python methods with no endpoint, which meant a latched
drawdown halt or a paused strategy could only be cleared by editing the state file.

* `POST /api/v5/risk/reset-kill-switch` — admin token, `{"reason": "..."}` of at least 8
  characters, writes `RISK_KILL_SWITCH_RESET` to `system_audit_events` with the before and
  after state, then notifies Telegram.
* `POST /api/v5/risk/strategies/{strategy_id}/unpause` — same auth, writes
  `STRATEGY_UNPAUSED`.
* `POST /risk/reset-profit-lock` on the NSE desk — clears the intraday floor.
* `GET /risk/state` on the NSE desk — guard state, cluster occupancy, calendar state.

`evaluate_daily_regime` now requires 60 bars (was 50).

## v7.1.6 — the strategy library replaces the hand-written set

The imported library (`base.py`, `library.py` plus four grouped modules) is now the strategy
layer: 19 strategies, each returning a `Signal` with its own entry, stop and target. The three
index-option strategies have no library equivalent and stay, for **22 in total**.

**Six ids are preserved.** `KULLAMAGGI_ORB_V1`, `RASCHKE_ADX_PB_V1`, `KOTEGAWA_25MA_MR_V4`,
`AZIZ_VWAP_SETUP_V1`, `SCHWARTZ_BREADTH_MOM_V1` and `GAP_AND_GO_V1` are registered under
`KULLAMAGI_ORB`, `RASCHKE_ADX_PULLBACK`, `KOTEGAWA_25MA_MR`, `AZIZ_VWAP_RECLAIM`,
`SCHWARTZ_BREADTH_MOMENTUM` and `GAP_AND_GO_MOMENTUM` (`LIB_ID_MAP`), so trade history, cluster
caps and the decision log keep working. The class attribute is rewritten too, so
`Signal.strategy_id` agrees with the registry key.

**Ten strategies retired** — no library counterpart: ALPHA_I_LEADERSHIP, CLEAN_BLOCK_ABSORPTION,
EMA_STACK_CONTINUATION, HIGH_RVOL_EXPANSION, RSI_RANGE_BREAKOUT, SWING_20EMA_TREND,
SWING_BREAKOUT_RETEST, SWING_LOW_VOL_ACCUM, SWING_SECTOR_ROTATION, VWAP_BAND_BOUNCE.

**Two behaviours changed and are worth knowing:**

1. *Plans now come from the strategy.* `scan_all_19_strategies` returns the strategy's own
   `entry_price`, `stop_loss` and `target_price`, and `strategy_desk.build_trigger` uses them.
   The generic 1.25×ATR / 2R plan remains only for the three index-option strategies.
2. *The two `OPT_*` library strategies run on the equity book.* They set `entry = close` and
   `stop = close + n × ATR` — the underlying's spot, not an option premium. Registering them as
   OPTIONS would have sized a ₹2,550 stock price as if it were a premium.

**Inputs the desk had to grow:** `build_market_bar_context` now computes `ema_9`, `sma_50`,
Bollinger bands (20, 2) and `avg_volume_20`, and both the SMA and the bands degrade over the
window that exists so an early-session bar is still usable. `iv_rank` has no feed, so it stays
at 50 and the two volatility-regime strategies do not fire — fail closed, not guessed.

**Pine Script:** the v5.4 scanner referenced `ALPHA_I_LEADERSHIP` and `CLEAN_BLOCK_ABSORPTION`,
both now gone. Updated to `BAND_BULL_3TO6_V1` and `VWAP_BREAKDOWN_SHORT_V1`; a stale id would
have been rejected as unknown by the webhook.

## v7.1.7 — screener package

`band_screener` and `news_stock_scanner` now delegate their rules to the `screener/` package,
and the alpha screener is new. `screener/adapters.py` builds the snapshots from
`build_market_bar_context`, so every screener, strategy and backtest reads one set of numbers.

**Two behaviour changes to expect:**

1. *Fewer band alerts.* The shared rule requires relative volume >= 1.2 and the price on the
   correct side of VWAP. The old local scan checked neither: a +4% move on average volume, or
   a gap already below VWAP, used to alert and now does not.
2. *News sentiment can flip.* `"ITC beaten down on weak demand"` used to score BULLISH, because
   `"beat"` matched inside `"beaten"`. Whole-word matching now reads it as bearish (via
   `"weak"`), and `"dismissed"` no longer counts as `"miss"`.

**Adapter detail worth remembering:** a snapshot's `volume` is the last bar's volume against
the per-bar 20-bar average. Feeding the cumulative session volume there inflated relative
volume roughly 24-fold, because one session is about 24 five-minute bars.

## v7.1.8 — the other engine

v7.1.1 fixed the losing-streak latch and the daily limits in the legacy ledger
(`risk_engine.PortfolioLedger`) and in the desk path. It did **not** fix `nse_desk/engine_v2.py`,
which has its own DB-driven breaker — and that is the engine the webhook path uses. Five defects
remained there, all confirmed and now fixed:

| # | Defect | Fix |
|---|---|---|
| 1 | Streak breaker never released: 3 stop-losses halted the desk for good | `_roll_session()` resets the streak at the first signal of a new session |
| 2 | `day_start_equity_paise` never written, so the 2% limit was measured from the original capital | the session roll sets it to current equity |
| 3 | R recomputed from the current stop, which TP1 moves to breakeven → 0R | risk is stored at entry (`initial_risk_per_unit_paise`) and R divides by it |
| 4 | R ignored entry charges | entry charges allocated per unit into the R |
| 5 | `abs(entry - stop)` accepted a stop on the wrong side of entry | refused, audited as `WRONG_SIDE_STOP` |

**Schema note:** `engine_state` is a new table created with `CREATE TABLE IF NOT EXISTS`, so it
needs no migration. `open_positions.initial_risk_per_unit_paise` is a new column, added to
existing databases by an idempotent `PRAGMA table_info` + `ALTER TABLE` step in
`nse_desk/db.py`. Rows written before the column existed fall back to `abs(entry - stop)`.

## v7.1.9 — the last two engine items

**The gate measured the wrong thing twice.** `SUM(completed_trades.net_pnl_paise)` is gross less
*exit* charges: the entry charge is stored once on the position and was never subtracted, so
every strategy's result was flattered. And `MAX(initial_risk_per_unit_paise * qty)` takes the
largest *leg* of a partial exit, so a position closed in three parts reported roughly a third of
the risk it took. The gate decides which strategies keep trading, so this was the most expensive
of the engine defects. It now joins `open_positions`, subtracts `entry_charges_paise` once, and
uses `initial_qty * initial_risk_per_unit_paise`.

**The day rolled only when a signal arrived.** `_roll_session()` was called from `submit_signal`
alone. An overnight position exiting at 09:15 — before any new signal — booked against
yesterday's `day_start_equity` and incremented yesterday's `consecutive_sl_count`, so a
first-of-day stop-out could trip the three-loss breaker on yesterday's count. `process_tick` and
`force_square_off` now roll the session before they touch the account.

## v7.1.10 — Android packaging

The APK is a Capacitor WebView. In the mode it shipped with, `server.url` pointed the WebView at
the FastAPI server and the bundled frontend was never used: the app was a browser tab with an
icon, and a blank page whenever the server was down.

* **Standalone is now the default.** `capacitor.config.ts` only sets `server.url` when
  `CAPACITOR_SERVER_URL` is non-empty, and `build_apk.sh` defaults it to empty. Unset, the
  dashboard ships inside the APK.
* **CORS added** (`app/main.py`). A bundled WebView loads from `capacitor://localhost`, so
  `/api/...` is cross-origin and needs a preflight. `CORSMiddleware` allows the capacitor and
  localhost origins with `X-Admin-Token` and the webhook headers; `CORS_ALLOW_ORIGINS` overrides.
  Credentials stay off because auth is a header, not a cookie.
* **The frontend resolves an API base** (`apiBase()` in `index.html`): empty when the page was
  served by FastAPI, `http://127.0.0.1:8000` when bundled, overridable at runtime through
  `window.__NODE709_API_BASE` or `localStorage['node709_api_base']`. Both the first request and
  the retry after a 401 use the resolved base.
* **Version stamps fixed.** `android-apk/package.json`, the workflow name and artifact,
  `manifest.json` and the APK guide all said v7.0.9 while the app was at v7.1.9.
  `tests/test_v7_20_android_packaging.py` now fails if any of them drifts from `version.py`.

**Test-stub note:** six test modules emulate `fastapi` so they can import `main` without a server.
Adding `CORSMiddleware` meant those stubs also had to expose `fastapi.middleware.cors` and give the
fake app an `add_middleware`. Same class of breakage as the missing `pydantic.Field` in v7.1.5 —
an import added to production code that the stubs did not know about.
