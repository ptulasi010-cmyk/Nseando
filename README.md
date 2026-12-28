# NIFTY 200 Paper Trader Master (`PAPER_ONLY`)

Unified Python 3.12 institutional paper-trading, screening, and research desk for NSE Nifty 200 equities and index options (`NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`, `SENSEX`), anchored to `₹1,00,00,000.00` virtual capital with `Decimal` precision and `Asia/Kolkata` (`IST`) timestamps.

## Repository Metrics (Verified)
* **Release Version:** `v7.1.11` (synced from `app/version.py`) — Android packaging: standalone APK, CORS, version stamps
* **Release Package Files:** `195` (`145` Python modules, approximately `26,614` Python lines in `app/`)
* **Registered Strategies:** `22` (`app/strategies_registry.py` + `app/strategies/`: 19 from the library, 3 index-option)
* **Automated Test Suite:** `337` unit/integration tests across `49` test modules (`app/tests/`), all passing
* **Strict Paper Mode:** `PAPER_ONLY=true` enforced by `app/guardrail_audit.py` and `.github/workflows/ci.yml`

## Project Layout

```text
Node709-Master/
├── .github/workflows/ci.yml        # Root GitHub Actions CI (guardrail audit + 337-test suite)
├── README.md                       # Single canonical project guide
├── QUICK_START.sh                  # Automated setup & server startup script
├── TELEGRAM_QUICK_START.sh         # Telegram alert setup helper
├── docs/archive/                   # Consolidated historical guides & release notes
└── app/
    ├── main.py                     # Primary FastAPI dashboard & webhook entry point (flattened)
    ├── run_nse_desk.py             # Standalone NSE Desk v2 runner
    ├── cost_and_tca.py             # Unified TCA wrapper delegating to nse_desk.cost_calculator
    ├── strategies_registry.py      # Single-source-of-truth registry for all 19 strategies
    ├── all_strategies_combined.py  # Compatibility shim re-exporting from strategies_registry
    ├── strategies/                 # library (19, Signal-returning) + 3 index-option modules
    ├── screener/                   # Band, alpha and news screeners + the snapshot adapters
    ├── nse_desk/                   # Merged Engine v2, SingleWriterDB, cost_calculator, guards, regime, rotation
    │                               #   + strategy_desk.py (runs all 19 strategies on the live feed)
    ├── pinescript/                 # Pine Script v5.4 & v6 webhook scanners
    ├── frontend/                   # PWA dashboard UI
    ├── data_feeds/                 # Historical & option-chain CSV loaders
    ├── requirements.txt            # Deduplicated, exact-pinned dependencies
    └── tests/                      # Full 337-test unittest suite (including test_money_and_costs.py)
```

## Capital and risk defaults

The NSE Desk defaults to **₹1,00,00,000 virtual capital** and **1.0% base risk per trade**.
`INITIAL_CAPITAL` and `BASE_RISK_PER_TRADE_PCT` are the canonical environment variables.
For backward compatibility, `INITIAL_CAPITAL_INR` and `MAX_RISK_PER_TRADE_PCT` are also accepted.
The launcher, `.env.example`, and NSE Desk settings use the same values.

## Quick Start

```bash
cd app
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Set strong PAPER_WEBHOOK_SECRET and PAPER_ADMIN_TOKEN (>= 24 chars) in .env
uvicorn main:app --host 127.0.0.1 --port 8000
```

## Running Guardrail Audit & Tests

```bash
cd app
PAPER_ONLY=true PAPER_WEBHOOK_SECRET=ci_test_webhook_secret_key_987654 \
  PYTHONPATH=. python -c "from guardrail_audit import audit_codebase_guardrails; assert audit_codebase_guardrails('.') == []"

PAPER_ONLY=true PAPER_WEBHOOK_SECRET=ci_test_webhook_secret_key_987654 \
  PYTHONPATH=. python -m unittest discover -s tests -p "test_*.py" -v
```

## Trading calendar

The NSE holiday list lives in `app/nse_desk/guards.py` and is the only copy in the codebase.

* **2026** — from NSE circular NSE/CMTR/71775 (12 Dec 2025) plus addendum NSE/CMTR/72260 (12 Jan 2026): 16 weekday closures.
* **2027** — **not published by NSE** as of 22 Dec 2026. Only a provisional floor of fixed-date holidays is present (26 Jan, 26 Mar, 14 Apr). Trading in 2027 is blocked unless `ALLOW_PROVISIONAL_CALENDAR=true`, because the festival dates cannot be derived. Add the published circular and move 2027 into `CALENDAR_YEARS` when it lands.

The desk prints the calendar state at startup (`[NSE DESK] trading calendar: ...`).

## Release packaging

Runtime state must not ship. `data/`, `*.db`, `*.sqlite`, `lifecycle_state.json` and `*_state.json` are
ignored by both `.gitignore` files; build release zips with the same exclusions:

```bash
zip -rq Node709.zip Node709-Master-v7.1.2 \
  -x "*.pyc" -x "*__pycache__*" -x "*.db" -x "*_state.json" -x "*/data/*"
```

## Strategy scan

All 19 registered strategies run against the live feed every 5 minutes inside 09:30–14:45 on
trading days (`nse_desk/strategy_desk.py`). Each symbol's candles go through the backtester's
own `build_market_bar_context`, so live and simulated verdicts share one definition.

| Setting | Default | Meaning |
|---|---|---|
| `STRATEGY_SCAN_ENABLED` | `true` | run the scan at all |
| `STRATEGY_SCAN_INTERVAL_MINUTES` | `5` | cycle cadence |
| `STRATEGY_SCAN_SYMBOLS` | blank | blank scans every feed symbol except `INDIA_VIX` |
| `MAX_OPEN_PER_CLUSTER` | `2` | correlated strategies cannot stack up |
| `MAX_NEW_SIGNALS_PER_CYCLE` | `3` | burst limit per cycle |
| `MAX_OPEN_DELIVERY_POSITIONS` | `10` | overnight (SWING) book limit |

Products: `INTRADAY_EQ` (squared off at 15:29), `DELIVERY_EQ` (held overnight, delivery
charges), `MONTHLY_SWING_OPT` (only when an option premium is available). Index spot is
refused — the index strategies act through options.

`GET /strategies` lists the 19 with their cluster; `GET /strategies/decisions` shows the most
recent decisions with the reason for each skip; `POST /runs/strategies` runs a cycle now.

## Operator controls

Risk controls latch on purpose; clearing one is a deliberate, recorded act.

| Route | Auth | Effect |
|---|---|---|
| `POST /api/v5/risk/reset-kill-switch` | admin token | clears the peak-drawdown and manual halts; audit row `RISK_KILL_SWITCH_RESET` |
| `POST /api/v5/risk/strategies/{id}/unpause` | admin token | returns a paused strategy to live; audit row `STRATEGY_UNPAUSED` |
| `POST /risk/reset-profit-lock` | webhook secret | clears the NSE desk's intraday profit-lock floor |
| `GET /risk/state` | none | guard state, cluster occupancy, calendar state |

Both reset routes require a reason of at least 8 characters and write the before/after state
to `system_audit_events` before they return. The losing-streak halt needs no endpoint: it
clears itself at the next session.

## Strategy library

`app/strategies/` holds two generations, both registered through `strategies_registry.py`:

* **the library** — 19 strategies in `library.py`, grouped as `intraday_champions`, `intraday_momentum`, `swing_trend` and `options_and_mr`. Each returns a `Signal` carrying its own entry, stop and target (RR 1.5–3.0), so the desk uses that plan instead of a generic ATR one. Six keep the ids the desk already traded, so history and cluster caps line up.
* **index options** — `INDEX_ORB_CE_OPTION`, `INDEX_ORB_PE_OPTION`, `VWAP_MOMENTUM_OPTION`. No library equivalent; they act on the index through options.

**22 strategies in total**, grouped into trigger clusters so correlated ideas cannot each open a position.

The library needs `ema_9`, `sma_50`, Bollinger (20, 2) and `avg_volume_20`, all of which
`build_market_bar_context` now computes. It also wants `iv_rank`; there is no implied-volatility
feed, so it stays at the neutral 50 and the two volatility-regime strategies never fire —
a deliberate fail-closed default rather than a guessed number.

Two library strategies are named `OPT_*` but price themselves off the **underlying's** spot
(`entry = close`, `stop = close + n x ATR`). They run on the equity book. Sending them down the
options path would size a stock price as if it were a premium.

## Screeners

`app/screener/` is the single rule set for screening; `screener/adapters.py` builds its
snapshots from the desk's candles via `build_market_bar_context`, so screeners, strategies and
backtests read the same numbers.

| Screener | Rule | Endpoint |
|---|---|---|
| **Band** | +3…+6% / −3…−6% **and** relative volume ≥ 1.2 **and** the right side of VWAP | `/api/v7/screener/bullish-3-to-6`, `/api/v7/screener/bearish-3-to-6` |
| **Alpha** | excess return over a benchmark ≥ 1.5pp, rel-vol ≥ 1.5, ADX ≥ 22, above VWAP, ranked | `/api/v7/screener/alpha` |
| **News** | whole-word keyword scoring → BULLISH / BEARISH / NEUTRAL | `/api/v7/screener/pipeline` |

`band_screener.scan_3_to_6_pct_movers` delegates to the package and keeps its old signature, so
the scanner and notifier are unchanged. **The volume and VWAP gates are new in v7.1.7:** a move
on average volume, or a gap already through VWAP, no longer alerts.

News matching is whole-word. Substring matching scored `"ITC beaten down on weak demand"` as
BULLISH because `"beat"` sits inside `"beaten"`.

## Android app

`android-apk/` packages `app/frontend` as an APK with Capacitor. Two modes, chosen by
`CAPACITOR_SERVER_URL`:

| Mode | Variable | WebView loads | Server needed |
|---|---|---|---|
| **Standalone** (default) | unset | the dashboard bundled in the APK | for data calls only |
| **Server** | `http://192.168.x.x:8000` or an HTTPS URL | that URL; bundled assets ignored | for everything |

```bash
cd android-apk && ./build_apk.sh debug     # standalone
CAPACITOR_SERVER_URL="http://192.168.1.5:8000" ./build_apk.sh debug   # server mode
```

Or push to GitHub and run **Actions → Build Android APK** (leave `server_url` blank for standalone).

A bundled WebView loads the page from `capacitor://localhost`, so `/api/...` is cross-origin:
`app/main.py` sends CORS for `capacitor://localhost` and the localhost origins, overridable with
`CORS_ALLOW_ORIGINS`. `apiBase()` in `index.html` resolves where the API lives — empty when the
page came from FastAPI, `http://127.0.0.1:8000` when bundled, and overridable at runtime with
`localStorage['node709_api_base']`.

No APK needed for a single user: the frontend is a PWA — Chrome → **Add to Home screen**.
