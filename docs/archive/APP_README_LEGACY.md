# Nifty 200 Paper Trader v7.0 Institutional (`PAPER_ONLY`)

A Python 3.12 paper-trading and research desk for NSE Nifty 200 equities and index options (`NIFTY` lot size `65`, `BANKNIFTY` lot size `30`), anchored to `₹1,00,00,000.00` virtual capital with `Decimal` precision and `Asia/Kolkata` (`IST`) timestamps.

## Key Guardrails & Regulatory Settings
* **Strict Paper Mode:** Zero live broker order placement; enforced by static checks in `guardrail_audit.py`.
* **NSE Options STT (w.e.f. April 1, 2026):** Options sell-side STT is set to `0.15%` per NSE Circular Ref. No. `02/2026` (`NSE/FATAX/73524`).
* **Fail-Fast Webhook Secret:** `PAPER_WEBHOOK_SECRET` must be set to a strong secret (`>= 12` chars and not a placeholder default).
* **Risk & Quotas:** `15` trades/day max (`5` Intraday, `3` Swing, `7` Options), `25%` server-enforced single-sector cap, `3%` daily drawdown kill-switch, and consecutive loss-streak guard (`3` consecutive losses).

## Setup & Running
1. Copy `.env.example` to `.env` and set `PAPER_WEBHOOK_SECRET` and `PAPER_ADMIN_TOKEN` (each at least 24 random characters; plus optional `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`). `setup_and_run.py` generates both. The server refuses to start without them.
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Run tests and guardrail audit:
   ```bash
   PYTHONPATH=. python -m unittest discover -s tests -p "test_*.py" -v
   PYTHONPATH=. python -c "from guardrail_audit import audit_codebase_guardrails; assert audit_codebase_guardrails('.') == []"
   ```
4. Start the API and PWA dashboard:
   ```bash
   uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
   Every route except the dashboard files and the TradingView webhook requires the `X-Admin-Token` header. The dashboard asks for the token once per browser tab. To reach the server from another device on your network, change the host to `0.0.0.0` and restrict access with your firewall. Do not expose this port to the internet.

## Master v6.0 Additions
* **19 Distinct Strategy Modules (`strategies/*.py`) + Extended Strategies (`extra_strategies.py`):** Every strategy has unique `Decimal` indicator logic, plus index/symbol filtering so option strategies only trigger on index/option underlyings (`NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`).
* **Pre-Market News, Sentiment & Clean Block-Deal Supply Absorption (`premarket_sentiment.py`):** 07:00–09:00 AM IST headline/block-floor extraction + Nifty 200 breadth check + post-09:30 AM IST ORB/VWAP/RVOL absorption override.
* **Automatic Equity Exit Kill-Switch (`equity_exit_hook.py`):** Computes net `Decimal` P&L after NSE charges and updates `PortfolioStabilizer` / loss-streak tracking automatically on equity exits.
* **Restored Deployment & CI Files:** `.python-version`, `.env.example`, `Dockerfile`, `.github/workflows/ci.yml`, and `pinescript/nifty200_paper_scanner_v5_4.pine`.

## Audit & Verification Status (v6.3)
1. **Equity Exit Kill-Switch Wired (`app/main.py`):** `POST /api/v5/paper-trades/equity/exit` calls `close_equity_position(...)` from `equity_exit_hook.py`, updating `desk.stabilizer` consecutive loss counters and kill-switch state automatically (`tests/test_equity_exit_kill_switch_api.py`).
2. **Webhook Guards Tested via FastAPI `TestClient` (`tests/test_webhook_rejections.py`):** Exercises `POST /api/v5/webhooks/tradingview` end-to-end for `401` (`INVALID_WEBHOOK_SECRET`), `409` (`DUPLICATE_SIGNAL_BLOCKED`), and `429` (`QUOTA_SECTOR_OR_RISK_GUARD_BLOCKED`) whenever `fastapi` + `httpx` are installed (runs automatically in `.github/workflows/ci.yml` and local `pip install -r requirements.txt`).
3. **Options STT Rate Verified (`cost_and_tca.py`):** Confirmed against **NSE Circular Ref. No. 02/2026 (Download Ref. No. `NSE/FATAX/73524`, dated March 31, 2026, effective April 1, 2026)**: STT on sale of an option in securities is **0.15%** on premium (revised from 0.10%), and **0.15%** on intrinsic value when exercised.
4. **Live Data & Historical 90-Day Data Boundary:** `app/main.py` initializes `SmartApiNifty200Scanner` with `_DefaultNoOpSmartClient()` by default so the server boots safely without credentials (`PAPER_ONLY=true`). To scan live market bars or ingest real 90-day option chains, supply Angel One credentials via `AngelOneConfig` / `AngelOneChainAdapter` (`angel_one_adapter.py`) or `angel_one_colab_fetcher.py` and load normalized historical bars into `data_feeds/`.


## Complete v7.0.8 Modules & Endpoints

- **Global + Local News Stock Picker (`news_stock_scanner.py`):** Scans global (Yahoo Finance, CNBC) and Indian (Moneycontrol, Economic Times, NSE RSS) feeds, matches NIFTY 200 symbols and sectors, scores catalyst bias, and dispatches Telegram alerts via `POST /api/v7/news/stock-picks`.
- **Unified Stock Selector (`unified_stock_selector.py`):** Evaluates stocks across all 19 strategies, bullish/bearish `±3%..±6%` band screeners, post-`09:30 IST` alpha block-deal absorption gate, global + local news, and trailing 90-day backtest filters via `POST /api/v7/stocks/unified-select`.
- **90-Day Strategy Win/Loss & Ratings (`strategy_90d_evaluator.py`, `run_90d_ratings_cli.py`):** Identifies the highest-winning strategy across Day 1 → Day 30 → Day 60 → Day 90, explains winning and losing conditions with exact percentages and 1–5 ratings, and exposes `POST /api/v7/strategies/90d-win-loss-rating`.
- **One-Command Angel One 90-Day Pipeline (`angel_90d_watchlist_pipeline.py`):** Authenticates via SmartAPI TOTP, fetches trailing 90 days of `FIFTEEN_MINUTE` NSE bars (`REAL_ANGEL_ONE_HIST`), saves CSVs, runs 90-day strategy ratings + `UnifiedStockSelector`, and sends Telegram alerts.
