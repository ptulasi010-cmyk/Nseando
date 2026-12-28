# Telegram Alerts & Trading Controls Setup Guide

## 🚀 Quick Setup (5 minutes)

### Step 1: Create a Telegram Bot

1. **Open Telegram** and search for `@BotFather`
2. **Send `/start`** to begin
3. **Send `/newbot`** and follow the prompts:
   - Bot name: "Nifty200 Paper Trader"
   - Bot username: "nifty200_trader_bot" (must end with `_bot`)
4. **Copy the Bot Token** (looks like: `123456789:ABCDefGHijKLmnoPQRstUVwxyz123456789`)

### Step 2: Get Your Chat ID

1. **Search for your bot** in Telegram and send any message
2. **Visit this URL** in browser (replace TOKEN):
   ```
   https://api.telegram.org/botTOKEN/getUpdates
   ```
3. **Find your Chat ID** in the response (look for `"id": 123456789`)

### Step 3: Configure Environment

Add to your `.env` file:

```bash
TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN_HERE
TELEGRAM_CHAT_ID=YOUR_CHAT_ID_HERE
```

**Example:**
```bash
TELEGRAM_BOT_TOKEN=123456789:ABCDefGHijKLmnoPQRstUVwxyz123456789
TELEGRAM_CHAT_ID=987654321
```

### Step 4: Test Connection

```bash
curl -X POST http://127.0.0.1:8000/api/v5/telegram/test \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "Test alert from Nifty200 Paper Trader"}'
```

✅ You should receive a message in Telegram!

---

## 📱 Alert Types

### 1. **Trade Entry Alerts**
Sent when a new position is opened:

```
[PAPER_ONLY] INTRADAY ENTRY
Symbol: RELIANCE (BUY) | Sector: ENERGY
Strategy: VWAP Momentum | Regime: BULLISH
Qty: 1 @ ₹2,850 (Notional: ₹2,850) | SL: ₹2,820
R:R Targets: 1:2 ₹2,880 | 1:4 ₹2,940 | 1:7 ₹3,030
Daily Quota: 3/5 (I:1/5, S:0/3, O:2/8)
```

### 2. **Trade Exit Alerts**
Sent when a position is closed:

```
[PAPER_ONLY] EXIT
Symbol: RELIANCE | Side: BUY
Entry: ₹2,850 | Exit: ₹2,880
P&L: +₹30 (+1.05%) | Fees: -₹10
Net P&L: +₹20
Trade Duration: 45 mins | Win Rate: 2/3
```

### 3. **Option Buy Alerts**
Sent when options positions are opened:

```
[PAPER_ONLY] OPTION BUY
Contract: NIFTY 25-DEC-26 20000 CE
Sizing: 1 lots (75 qty) | Spread: 0.5% | IV: 65%
Entry: ₹450 | SL (-30%): ₹315 | TGT (+60%): ₹720
Daily Quota: 1/8
```

### 4. **System Alerts**
Trading paused, drawdown limits hit, etc:

```
⚠️ TRADING PAUSED
Reason: Daily loss limit (-25%) reached
Resume trading after market close
```

---

## 🎮 Trading Controls via API

### 1. **Pause/Resume Trading**

**Pause all trading:**
```bash
curl -X POST http://127.0.0.1:8000/api/v5/lifecycle/transition \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "new_state": "paused",
    "reason": "Manual pause - Taking a break"
  }'
```

**Resume trading:**
```bash
curl -X POST http://127.0.0.1:8000/api/v5/lifecycle/transition \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "new_state": "active",
    "reason": "Resuming after break"
  }'
```

### 2. **Check Trading Status**

```bash
curl http://127.0.0.1:8000/api/v5/lifecycle/state \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN"
```

**Response:**
```json
{
  "state": "active",
  "last_transition_at": "2026-12-02T20:56:00Z",
  "transitions": [
    {
      "from_state": "paused",
      "to_state": "active",
      "reason": "Resuming after break",
      "timestamp": "2026-12-02T20:56:00Z"
    }
  ]
}
```

### 3. **View Current Quotas**

```bash
curl http://127.0.0.1:8000/api/v5/paper-trades/quotas \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN"
```

**Response:**
```json
{
  "intraday_used": 3,
  "intraday_cap": 5,
  "swing_used": 2,
  "swing_cap": 3,
  "options_used": 5,
  "options_cap": 8,
  "total_used": 10,
  "total_cap": 16,
  "daily_pnl": 450.50,
  "max_drawdown_pct": -12.5,
  "can_trade": true,
  "blocking_reason": null
}
```

### 4. **Get Daily Summary**

```bash
curl -X POST http://127.0.0.1:8000/api/v5/reports/daily-summary \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-02"}'
```

---

## 📊 Dashboard Controls

### Via Web Dashboard

1. **Open:** http://127.0.0.1:8000/
2. **Enter Admin Token:** Paste the 32-character token
3. **Features Available:**
   - View all open trades
   - Close individual positions
   - Pause/Resume trading
   - View P&L and performance
   - Check trading quotas

### Via Swagger UI

1. **Open:** http://127.0.0.1:8000/docs
2. **Authentication:** Add X-Admin-Token header
3. **Try out** any endpoint interactively

---

## 🔄 Automated Workflow with Telegram

### Example: Monitor & Auto-Alert

**Using CRON to run periodic checks:**

```bash
# Add to crontab
*/30 * * * * cd /path/to/app && python3 -c "
import requests
import os

ADMIN_TOKEN = os.getenv('PAPER_ADMIN_TOKEN')
BASE_URL = 'http://127.0.0.1:8000'

# Get current quotas
resp = requests.get(
    f'{BASE_URL}/api/v5/paper-trades/quotas',
    headers={'X-Admin-Token': ADMIN_TOKEN}
)
quotas = resp.json()

# Alert if near daily limit
if quotas['total_used'] >= quotas['total_cap'] - 2:
    requests.post(
        f'{BASE_URL}/api/v5/telegram/test',
        json={'message': f'⚠️ Quota limit approaching: {quotas[\"total_used\"]}/{quotas[\"total_cap\"]}'},
        headers={'X-Admin-Token': ADMIN_TOKEN}
    )
"
```

---

## 🎯 Trading State Machine

```
                    ┌─────────┐
                    │ STARTED │
                    └────┬────┘
                         │
                         ▼
                    ┌─────────┐
                    │ ACTIVE  │◄─────────────────┐
                    └────┬────┘                  │
                         │                       │
              ┌──────────┴───────────┐           │
              │                      │           │
              ▼                      ▼           │
         ┌──────────┐          ┌──────────┐     │
         │ PAUSED   │◄────────►│ LOCKED   │     │
         └──────────┘          └──────────┘     │
              │                      │           │
              └──────────┬───────────┘           │
                         │                       │
                         ▼                       │
                    ┌─────────┐                  │
                    │ STOPPED │                  │
                    └─────────┘                  │
                         ▲                       │
                         │                       │
                         └───────────────────────┘
```

### States:
- **STARTED**: Initial state after app launch
- **ACTIVE**: Trading enabled
- **PAUSED**: Manual pause (can resume)
- **LOCKED**: Auto-locked (drawdown limit, quota exhausted)
- **STOPPED**: End of trading session

---

## 📋 Common Commands

### Monitor Mode (every 30 mins)
```bash
watch -n 1800 'curl -s http://127.0.0.1:8000/api/v5/paper-trades/quotas \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" | jq .'
```

### Send Custom Alert
```bash
curl -X POST http://127.0.0.1:8000/api/v5/telegram/test \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "message": "🎯 Custom alert message here"
  }'
```

### Check App Health
```bash
curl http://127.0.0.1:8000/ \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN"
```

---

## 🔐 Security Notes

1. **Never share your Bot Token** - It controls your bot
2. **Never share your Chat ID** - It identifies your Telegram chat
3. **Admin Token in .env** - Keep `.env` file secure, don't commit to git
4. **Use HTTPS in production** - For cloud deployments
5. **IP Whitelist** - Consider firewalling port 8000 to trusted IPs only

---

## ✅ Troubleshooting

### No alerts received?
1. Check `.env` file has correct `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`
2. Test with `/api/v5/telegram/test` endpoint
3. Verify bot is not blocked in Telegram
4. Check firewall allows outbound to `api.telegram.org`

### Can't pause trading?
1. Verify admin token is correct
2. Check trading state: `/api/v5/lifecycle/state`
3. Ensure trading is in ACTIVE state

### Quotas not updating?
1. Restart the application
2. Check database connection
3. Verify trades are actually executing

### Telegram test works but trade alerts don't?
1. Ensure Telegram is enabled in app config
2. Check strategy code has `notify_telegram=True`
3. Run strategy scan to generate alerts

---

## 📞 Support

For issues or feature requests:
1. Check application logs: `app.log`
2. Verify .env configuration
3. Test endpoints with curl
4. Review test suite: `tests/test_telegram_all_alerts_v705.py`

---

**Version:** Nifty 200 Paper Trader v7.0.9  
**Last Updated:** 2026-12-02  
**Admin Token Format:** 32 alphanumeric characters  
**Bot Token Format:** `123456789:ABCDEFGHijklmnoPQRstuvwxyz123`
