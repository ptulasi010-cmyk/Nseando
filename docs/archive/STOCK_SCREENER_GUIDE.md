# 📊 Stock Screener Guide - Nifty 200 Paper Trader

## Overview

Your Nifty 200 Paper Trader has **5 integrated screeners** that work together to identify the best trading opportunities:

```
┌─────────────────────────────────────────────────────────────────┐
│                    UNIFIED STOCK SELECTOR                       │
│              (Combines ALL 5 Screeners Below)                   │
└─────────────────────────────────────────────────────────────────┘
  │
  ├─→ 🎯 19 Strategies Screener
  ├─→ 📈 Bullish/Bearish Band Screener (±3-6%)
  ├─→ 🔐 Alpha Gate (Block Deal Absorption)
  ├─→ 📰 News Stock Scanner (Global + Local)
  └─→ 📊 90-Day Backtest Ratings
```

---

## 🎯 Screener #1: **19 Strategies Screener**

### How It Works

Scans all **19 trading strategies** registered in the system to find stocks that match each strategy's exact entry conditions:

#### **Strategies Included:**

| # | Strategy Name | Entry Signal | Best For |
|---|---|---|---|
| 1 | **Aziz VWAP Reclaim** | Price reclaims VWAP | Mean reversion |
| 2 | **EMA Stack Continuation** | Price above stacked EMAs | Trending |
| 3 | **Gap and Go Momentum** | Opening gap + momentum | Opening gaps |
| 4 | **Swing 20 EMA Trend** | Price above 20 EMA | Swing trades |
| 5 | **RSI Range Breakout** | RSI breaks extreme levels | Reversal trades |
| 6 | **Swing Sector Rotation** | Sector rotation signals | Multi-day swings |
| 7 | **VWAP Momentum Option** | VWAP + momentum + options | Option buyers |
| 8 | **Alpha I Leadership** | Momentum + breakout | Intraday |
| 9-19 | **Other Strategies** | Various patterns | Different markets |

### API Endpoint

```bash
# Get strategies for a specific stock
curl -X GET "http://127.0.0.1:8000/api/v7/stocks/scan-19-strategies" \
  -H "X-Admin-Token: YOUR_TOKEN"

# Post candle data to scan
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {
      "INFY": [{"ts": "2026-12-02T10:00:00", "open": 2800, "high": 2820, "low": 2790, "close": 2815, "volume": 1000000}],
      "TCS": [{"ts": "2026-12-02T10:00:00", "open": 4500, "high": 4520, "low": 4480, "close": 4505, "volume": 800000}]
    }
  }'
```

### Example Output

```json
{
  "top_candidates": [
    {
      "symbol": "INFY",
      "top_strategy_id": "ema_stack_continuation",
      "top_strategy_bucket": "STRONG_BUY",
      "matched_strategies": [
        {"strategy_id": "ema_stack_continuation", "signal": "EMA stack above price"},
        {"strategy_id": "aziz_vwap_reclaim", "signal": "VWAP support"}
      ]
    }
  ]
}
```

---

## 📈 Screener #2: **Band Screener (±3-6% Movers)**

### How It Works

Identifies stocks moving **3-6% in either direction** from reference price in current session:

#### **Two Variants:**

**A. Bullish 3-6% Screener**
- Stocks up 3-6% from previous close OR session open
- Uses: Previous close, Session open (9:15 AM IST), Current LTP
- Relative Volume (RVOL) confirmation needed
- Direction: **BUY**

**B. Bearish 3-6% Screener**
- Stocks down 3-6% from previous close OR session open
- Direction: **SELL/SHORT**

### Calculation Logic

```
Percentage Change = ((Current Price - Reference Price) / Reference Price) × 100

If 3% ≤ Pct Change ≤ 6%:
  → Signal = BULLISH_3_TO_6
Else If -6% ≤ Pct Change ≤ -3%:
  → Signal = BEARISH_3_TO_6
Else:
  → Signal = NONE (No action)
```

### API Endpoints

```bash
# Get bullish 3-6% movers
curl -X GET "http://127.0.0.1:8000/api/v7/screener/bullish-3-to-6?notify=false" \
  -H "X-Admin-Token: YOUR_TOKEN"

# Get bearish 3-6% movers
curl -X GET "http://127.0.0.1:8000/api/v7/screener/bearish-3-to-6?notify=false" \
  -H "X-Admin-Token: YOUR_TOKEN"
```

### Example Response

```json
{
  "screener": "BULLISH_3_TO_6",
  "timestamp": "2026-12-02T10:30:00+05:30",
  "hits": [
    {
      "symbol": "RELIANCE",
      "direction": "BULLISH_3_TO_6",
      "current_price": 3050.50,
      "ref_price": 2980.00,
      "pct_change": 2.37,
      "ref_mode": "prev_close",
      "bar_volume": 2500000,
      "session_volume": 15000000
    }
  ],
  "total": 8
}
```

---

## 🔐 Screener #3: **Alpha Gate (Block Deal Absorption)**

### How It Works

Identifies **institutional block deals** and confirms if the market has cleanly absorbed the stake:

#### **Entry Conditions:**

1. ✅ Time check: After 09:30 IST
2. ✅ Stake clarity: Block was cleared cleanly
3. ✅ Price levels: LTP > Block Price > ORB 15M High > VWAP
4. ✅ Momentum: Relative Volume (RVOL) > 2.0x

### Decision Logic

```
Time < 09:30 IST?
├─ YES → BLOCKED (wait for market open)
└─ NO ↓

Stake cleared cleanly?
├─ NO → REJECTED (unclear supply/demand)
└─ YES ↓

LTP > Block Price AND
LTP > ORB 15M High AND
LTP > VWAP AND
RVOL > 2.0?
├─ YES → ✅ BUY (CLEAN_BLOCK_ABSORPTION_RECLAIM)
└─ NO → ⏳ WAIT (await confirmation)
```

### Entry Setup

```
Entry:  LTP (Current price)
Stop:   max(Block Price, VWAP) OR 1.5% below LTP (if stop too tight)
Target: Varies (based on breakout extent)
```

### API Usage

```bash
# Check alpha gate decision for a stock
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {"INFY": [...]},
    "require_alpha_gate": true,
    "block_deal_meta": {
      "INFY": {
        "block_price": 2800.00,
        "stake_cleared_cleanly": true
      }
    }
  }'
```

---

## 📰 Screener #4: **News Stock Scanner**

### How It Works

Real-time news analysis across **global + local sources** to find stocks with market catalysts:

#### **News Sources:**

| Source | Region | Frequency |
|--------|--------|-----------|
| Yahoo Finance | Global | Real-time |
| CNBC | Global | Real-time |
| Bloomberg | Global | Intraday |
| Moneycontrol | India | Real-time |
| Economic Times | India | Real-time |
| NSE RSS Feed | India | Official |

### Matching Algorithm

```
For each news headline:
  1. Extract keywords (earnings, acquisition, breakout, etc.)
  2. Match against NIFTY 200 symbols
  3. Match against sectors (IT, Banking, Auto, etc.)
  4. Calculate catalyst score (0-100)
  5. If score ≥ min_score → Flag as potential trade
```

### Catalyst Scoring

```
Bullish Keywords: +10 points
  - "breakout", "approval", "rally", "surge", "up", "gains"

Bearish Keywords: -10 points
  - "selloff", "crash", "decline", "loss", "down", "weak"

Event Keywords: +5 to +20 points
  - "earnings", "IPO", "acquisition", "dividend", "split"

Sector Keywords: +3 points
  - Sector rotation signals
```

### API Endpoint

```bash
# Scan for news-based stock picks
curl -X POST "http://127.0.0.1:8000/api/v7/news/stock-picks" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "min_score": 15.00,
    "notify_telegram": true
  }'

# Or use in unified selector
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {...},
    "require_news": true,
    "news_min_score": 15.00
  }'
```

### Example Response

```json
{
  "stock_picks": [
    {
      "symbol": "TCS",
      "sector": "IT",
      "headline": "TCS Q2 earnings beat estimates by 12%",
      "catalyst_score": 42.5,
      "matched_symbols": ["TCS"],
      "matched_sectors": ["IT"],
      "source": "Economic Times",
      "published": "2026-12-02T09:15:00+05:30"
    }
  ]
}
```

---

## 📊 Screener #5: **90-Day Backtest Ratings**

### How It Works

Runs each stock through **all 19 strategies** using **90 days of historical data** to rate their effectiveness:

#### **Rating Metrics:**

| Metric | Calculation | Use |
|--------|-------------|-----|
| **Win Rate %** | (Winning trades / Total trades) × 100 | Quality of signals |
| **Profit Factor** | (Gross profit / Gross loss) | Risk/reward ratio |
| **Total Trades** | Count in 90 days | Signal frequency |
| **Days 1-30 Win %** | Wins in first month | Early performance |
| **Days 60-90 Win %** | Wins in last month | Consistency |

### Rating Buckets

```
⭐⭐⭐⭐⭐ EXCELLENT (5★): Win Rate > 65%, Profit Factor > 2.0
⭐⭐⭐⭐  VERY GOOD (4★): Win Rate > 55%, Profit Factor > 1.5
⭐⭐⭐    GOOD (3★):       Win Rate > 45%, Profit Factor > 1.0
⭐⭐     FAIR (2★):       Win Rate > 35%, Profit Factor > 0.5
⭐      POOR (1★):       Win Rate < 35%, Profit Factor < 0.5
```

### API Endpoint

```bash
# Get 90-day ratings for strategies
curl -X GET "http://127.0.0.1:8000/api/v7/strategies/90d-win-loss-rating" \
  -H "X-Admin-Token: YOUR_TOKEN"

# Example: Get top-rated strategy for INFY
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {"INFY": [...]},
    "min_90d_trades": 5,
    "min_90d_win_rate": 0.50,
    "min_90d_profit_factor": 1.0
  }'
```

### Example Response

```json
{
  "strategy": "ema_stack_continuation",
  "symbol": "INFY",
  "backtest_period": "90 days",
  "total_trades": 23,
  "winning_trades": 15,
  "losing_trades": 8,
  "win_rate_pct": 65.22,
  "profit_factor": 2.15,
  "ratings": {
    "day_1_to_30_win_pct": 68.5,
    "day_30_to_60_win_pct": 64.2,
    "day_60_to_90_win_pct": 61.8,
    "consistency_rating": "STABLE"
  }
}
```

---

## 🎯 **Unified Stock Selector (Master Screener)**

### How It All Comes Together

The **Unified Stock Selector** combines all 5 screeners with smart filtering:

```
Step 1: Filter by 19 Strategies
        ↓
Step 2: Optionally filter by Band Screener (±3-6%)
        ↓
Step 3: Optionally apply Alpha Gate (Block deals)
        ↓
Step 4: Optionally require News catalyst
        ↓
Step 5: Filter by 90-Day Backtest metrics
        ↓
Step 6: Composite scoring + Ranking
        ↓
Step 7: Return Top N candidates with reasons
```

### Complete API Example

```bash
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {
      "INFY": [{"ts": "...", "open": 2800, "high": 2820, "low": 2790, "close": 2815, "volume": 1000000}],
      "TCS": [{"ts": "...", "open": 4500, "high": 4520, "low": 4480, "close": 4505, "volume": 800000}],
      "RELIANCE": [...]
    },
    "require_band_screener": false,      # Optional: only ±3-6% movers
    "require_alpha_gate": false,          # Optional: only block deal absorption
    "require_news": false,                # Optional: only news-driven stocks
    "news_min_score": 15.00,              # Minimum news catalyst score
    "min_90d_trades": 5,                  # Minimum 90-day backtest trades
    "min_90d_win_rate": 0.50,            # Minimum 50% win rate
    "min_90d_profit_factor": 1.0,        # Minimum 1.0 profit factor
    "top_n": 10,                          # Return top 10 candidates
    "notify_telegram": true,              # Send Telegram alert
    "data_source_label": "REAL_ANGEL_ONE" # or "NON_REAL_SYNTHETIC"
  }'
```

### Example Output

```json
{
  "top_candidates": [
    {
      "symbol": "INFY",
      "sector": "IT",
      "composite_score": 87.5,           # 0-100
      "recommended_side": "BUY",
      "top_strategy_id": "ema_stack_continuation",
      "top_strategy_bucket": "STRONG_BUY",
      "matched_strategies": [
        {
          "strategy_id": "ema_stack_continuation",
          "signal": "EMA stack above price, strong uptrend"
        },
        {
          "strategy_id": "aziz_vwap_reclaim",
          "signal": "VWAP support confirmed"
        }
      ],
      "band_screener": {
        "direction": "BULLISH_3_TO_6",
        "pct_change": 4.2,
        "session_volume": 15000000
      },
      "alpha_gate": {
        "allow_trade": true,
        "reason": "CLEAN_BLOCK_ABSORPTION_RECLAIM",
        "entry_price": 2815.00,
        "stop_price": 2765.50
      },
      "news_hits": [
        {
          "headline": "INFY Q2 earnings beat estimates",
          "catalyst_score": 42.5,
          "source": "Economic Times"
        }
      ],
      "backtest_90d": {
        "total_trades": 23,
        "win_rate_pct": 65.22,
        "profit_factor": 2.15,
        "rating": "EXCELLENT"
      }
    }
  ],
  "total_candidates": 1,
  "rejected_summary": {
    "TCS": "FAILED_90D_WIN_RATE_THRESHOLD",
    "RELIANCE": "NO_19_STRATEGY_MATCH"
  }
}
```

---

## 📱 **Using Screeners with Telegram**

All screeners can send **real-time Telegram alerts**:

```bash
# Send bullish 3-6% movers to Telegram
curl -X GET "http://127.0.0.1:8000/api/v7/screener/bullish-3-to-6?notify=true" \
  -H "X-Admin-Token: YOUR_TOKEN"

# Alert format in Telegram:
# 📈 BULLISH 3-6% MOVERS
# 
# RELIANCE: +4.2% (₹3050 | Vol: 25M)
# INFY: +3.8% (₹2815 | Vol: 15M)
# TCS: +3.5% (₹4505 | Vol: 12M)
# ... and more
```

---

## ⚡ **Quick Start Examples**

### Example 1: Find All Bullish Candidates

```bash
# Step 1: Get 15-min candles from your data feed
# Step 2: Scan with unified selector (all filters OFF)
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {...},
    "require_band_screener": false,
    "require_alpha_gate": false,
    "require_news": false,
    "top_n": 10
  }'
```

### Example 2: Find Aggressive Setups (All Conditions Met)

```bash
# Combine ALL screeners: 19 Strategies + Band + Alpha + News + 90D ratings
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {...},
    "require_band_screener": true,       # Must be 3-6% mover
    "require_alpha_gate": true,          # Must pass block deal check
    "require_news": true,                # Must have news catalyst
    "min_90d_win_rate": 0.65,           # Excellent win rate only
    "top_n": 5                           # Only the best 5
  }'
```

### Example 3: Conservative Setup (Strategy + 90D Rating)

```bash
# Conservative: 19 Strategies + solid 90-day performance
curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {...},
    "require_band_screener": false,
    "require_alpha_gate": false,
    "require_news": false,
    "min_90d_trades": 10,
    "min_90d_win_rate": 0.50,
    "top_n": 15
  }'
```

---

## 🔧 **Configuration & Tuning**

### Key Parameters

| Parameter | Default | Range | Effect |
|-----------|---------|-------|--------|
| `news_min_score` | 15.0 | 1-100 | Lower = more news alerts |
| `min_90d_trades` | 0 | 0-500 | Higher = only frequent patterns |
| `min_90d_win_rate` | 0.0 | 0-1.0 | Higher = only high-quality setups |
| `min_90d_profit_factor` | 0.0 | 0-10.0 | Higher = better risk/reward |
| `breadth_adv_dec_ratio` | 1.5 | 0.5-5.0 | Market breadth threshold |
| `top_n` | 10 | 1-100 | Number of candidates to return |

### Tuning Tips

**For Aggressive Trading:**
```json
{
  "require_band_screener": true,
  "require_alpha_gate": true,
  "require_news": true,
  "min_90d_win_rate": 0.65,
  "top_n": 3
}
```

**For Moderate Trading:**
```json
{
  "require_band_screener": false,
  "require_alpha_gate": true,
  "require_news": false,
  "min_90d_win_rate": 0.50,
  "top_n": 10
}
```

**For Conservative Trading:**
```json
{
  "require_band_screener": false,
  "require_alpha_gate": false,
  "require_news": false,
  "min_90d_win_rate": 0.45,
  "top_n": 20
}
```

---

## 📊 **Data Sources**

### Real-Time Data (Angel One API)

```bash
# Run complete pipeline with real data
python angel_90d_watchlist_pipeline.py

# This:
# 1. Authenticates with Angel One
# 2. Fetches 90 days of FIFTEEN_MINUTE bars
# 3. Runs all screeners
# 4. Sends Telegram alerts
# 5. Saves results to CSV
```

### Synthetic Data (Testing)

```bash
# Use default synthetic candles (included)
# Useful for testing without real market data

curl -X POST "http://127.0.0.1:8000/api/v7/stocks/unified-select" \
  -H "X-Admin-Token: YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "candles_by_symbol": {...},
    "data_source_label": "NON_REAL_SYNTHETIC"
  }'
```

---

## ✅ **Verification Checklist**

Before using screeners in live trading:

- [ ] Telegram alerts are configured (`@T_fathetbot`)
- [ ] API token is valid and has admin permissions
- [ ] Candle data is accurate (OHLCV format)
- [ ] 90-day historical data available for backtesting
- [ ] News scanner successfully connects to sources
- [ ] Dashboard shows live market data
- [ ] Block deal metadata is current (if using alpha gate)
- [ ] Email/Telegram notifications working

---

## 🚀 **Next Steps**

1. **Configure your preferences** (aggressive/moderate/conservative)
2. **Feed real or synthetic candles** to the screeners
3. **Monitor Telegram alerts** for opportunities
4. **Execute trades** via dashboard or trading_controller.py
5. **Review rejected stocks** to understand filtering logic
6. **Tune parameters** based on your results

---

**Questions?** Check the main documentation:
- `TELEGRAM_ALERTS_SETUP.md` - Telegram configuration
- `TRADING_CONTROLS_GUIDE.md` - Automate trading
- `README.md` - Complete API reference

