# 🎮 Telegram Alerts & Trading Controls - Complete Implementation Guide

## Overview

Your Nifty 200 Paper Trader now has **three ways** to control trading and receive alerts:

1. **📱 Telegram Bot** - Receive real-time alerts and control trading
2. **🌐 Web Dashboard** - Visual interface at http://127.0.0.1:8000/
3. **⚙️ API Commands** - Programmatic control via REST API

---

## ⚡ 5-Minute Quick Start

### Step 1: Create Telegram Bot (2 minutes)

```bash
# 1. Open Telegram, search for @BotFather
# 2. Send /start, then /newbot
# 3. Follow prompts:
#    Name: "Nifty200 Paper Trader"
#    Username: "nifty200_trader_bot" (must end with _bot)
# 4. Copy the TOKEN you receive
```

### Step 2: Get Your Chat ID (1 minute)

```bash
# After messaging your bot, run this in browser:
# https://api.telegram.org/botTOKEN/getUpdates
# Look for "id": YOUR_CHAT_ID in the response
```

### Step 3: Configure .env (1 minute)

```bash
cd /workspaces/Node709/app

# Edit .env file
cat >> .env << 'EOF'

# Telegram Configuration
TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN_HERE
TELEGRAM_CHAT_ID=YOUR_CHAT_ID_HERE
EOF

# Test it
curl -X POST http://127.0.0.1:8000/api/v5/telegram/test \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "✅ Test successful!"}'
```

✅ **Done!** You'll receive a Telegram message.

---

## 📊 Control Trading Via 3 Methods

### Method 1: Python CLI Tool (Easiest)

```bash
# Navigate to app directory
cd /workspaces/Node709/app

# Check status
python3 trading_controller.py status

# Pause trading
python3 trading_controller.py pause --reason "Taking a break"

# Resume trading  
python3 trading_controller.py resume --reason "Back to trading"

# Stop trading (end of day)
python3 trading_controller.py stop --reason "Market closed"

# Send Telegram alert
python3 trading_controller.py alert "🎯 Important market news"

# Monitor continuously (every 30s)
python3 trading_controller.py monitor --interval 30
```

### Method 2: Bash Shell Commands (Quick)

```bash
# Source the commands file
source trading_commands.sh

# Now use convenience functions
status_report                    # Full status
check_quotas                     # Daily quotas
pause_trading "Quick break"      # Pause
resume_trading "Back on"         # Resume
monitor_quotas 60                # Monitor every 60s
send_alert "🚨 Alert message"    # Custom alert
```

### Method 3: Direct curl API (Programmatic)

```bash
# Get current trading state
curl http://127.0.0.1:8000/api/v5/lifecycle/state \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" | jq .

# Pause trading
curl -X POST http://127.0.0.1:8000/api/v5/lifecycle/transition \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "new_state": "paused",
    "reason": "Taking break"
  }' | jq .

# Resume trading
curl -X POST http://127.0.0.1:8000/api/v5/lifecycle/transition \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "new_state": "active",
    "reason": "Back to trading"
  }' | jq .

# Get quotas
curl http://127.0.0.1:8000/api/v5/paper-trades/quotas \
  -H "X-Admin-Token: YOUR_ADMIN_TOKEN" | jq .
```

---

## 📱 Alert Types & Examples

### 1. Trade Entry Alerts

Automatic alerts when trades are executed:

```
[PAPER_ONLY] INTRADAY ENTRY
Symbol: TCS (BUY) | Sector: IT
Strategy: VWAP Momentum | Regime: BULLISH
Qty: 2 @ ₹4,200 (Notional: ₹8,400) | SL: ₹4,100
R:R Targets: 1:2 ₹4,300 | 1:4 ₹4,500 | 1:7 ₹4,700
Daily Quota: 2/5 (I:2/5, S:0/3, O:0/8)
```

### 2. Trade Exit Alerts

Sent when positions close:

```
[PAPER_ONLY] EXIT
Symbol: TCS | Side: BUY
Entry: ₹4,200 | Exit: ₹4,320
P&L: +₹240 (+5.7%) | Fees: -₹30
Net P&L: +₹210
Duration: 2h 15m | Win Rate: 3/4
```

### 3. Options Buy Alerts

For options positions:

```
[PAPER_ONLY] OPTION BUY
Contract: NIFTY 25-DEC-26 20000 CE
Sizing: 1 lots (75 qty) | Spread: 0.5% | IV: 68%
Entry: ₹450 | SL (-30%): ₹315 | TGT (+60%): ₹720
Daily Quota: 1/8
```

### 4. System Alerts

Manual or automatic system events:

```
⚠️ TRADING PAUSED
Reason: Daily loss limit (-25%) reached
Resume trading after market close

▶️ TRADING RESUMED
Reason: Manual resume by trader
Time: 09:30 AM

🛑 TRADING STOPPED
Reason: End of trading session
Daily Summary: 5 trades, +₹1,250 P&L
```

---

## 🔄 Real-World Workflows

### Workflow 1: Morning Trading Session

```bash
#!/bin/bash
# start_trading.sh

source trading_commands.sh

echo "🌅 Starting trading session..."
health_check

echo "▶️ Resuming trading..."
resume_trading "Morning session start"

echo "📊 Showing status..."
status_report

echo "📡 Monitoring quotas..."
monitor_quotas 60
```

### Workflow 2: Automatic Pause on Loss Limit

```bash
#!/bin/bash
# auto_pause.sh - Run every minute

source trading_commands.sh

# Check current P&L
QUOTAS=$(curl -s http://127.0.0.1:8000/api/v5/paper-trades/quotas \
  -H "X-Admin-Token: $PAPER_ADMIN_TOKEN")

PNL=$(echo $QUOTAS | jq '.daily_pnl')
CAN_TRADE=$(echo $QUOTAS | jq '.can_trade')

if [ "$CAN_TRADE" = "false" ]; then
    REASON=$(echo $QUOTAS | jq -r '.blocking_reason')
    send_alert "⚠️ AUTO-PAUSED: $REASON"
    pause_trading "$REASON"
fi
```

### Workflow 3: End of Day Report

```bash
#!/bin/bash
# end_of_day.sh

source trading_commands.sh

echo "📋 End of day report..."
get_daily_summary "$(date +%Y-%m-%d)"

echo "🛑 Stopping trading..."
stop_trading "End of trading day"

echo "✅ Report sent to Telegram"
```

---

## 📊 Dashboard Controls

### Access Dashboard

1. **Open in Browser:**
   ```
   http://127.0.0.1:8000/
   ```

2. **Enter Admin Token:**
   - Paste your 32-character `PAPER_ADMIN_TOKEN`
   - Your dashboard is loaded securely per browser tab

### Dashboard Features

| Feature | What It Does |
|---------|-------------|
| **Portfolio Overview** | See all open trades and P&L |
| **Pause/Resume Button** | Quick toggle for trading |
| **Quota Dashboard** | Real-time view of daily limits |
| **P&L Chart** | Visual performance tracking |
| **Trade List** | All trades with entry/exit details |
| **Strategy Stats** | Win rate and performance by strategy |
| **Close Trade Button** | Manually exit positions |
| **Daily Summary** | Today's trades and statistics |

---

## 🔐 Security Best Practices

### 1. Keep Tokens Secure

```bash
# ✅ DO: Store in .env
TELEGRAM_BOT_TOKEN=123...
PAPER_ADMIN_TOKEN=abc...

# ❌ DON'T: Commit to git
git config core.excludesfile ~/.gitignore
echo ".env" >> ~/.gitignore
```

### 2. Telegram Security

```bash
# Never share:
# - Bot Token (controls your bot)
# - Chat ID (identifies you)
# - Admin Token (controls trading)

# Keep restricted to your phone/desktop
```

### 3. Network Security

```bash
# Production: Use HTTPS
# Development: Keep to localhost (127.0.0.1)

# Firewall port 8000
ufw allow from 127.0.0.1 to any port 8000
```

---

## 🐛 Troubleshooting

### No Telegram Alerts?

```bash
# 1. Check configuration
grep -E "TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID" .env

# 2. Test Telegram connection
python3 trading_controller.py status

# 3. Verify bot received message
curl -s "https://api.telegram.org/botTOKEN/getUpdates" | jq .

# 4. Check application logs
tail -100 nifty200_paper.db.log
```

### Can't Pause/Resume Trading?

```bash
# 1. Verify admin token
echo $PAPER_ADMIN_TOKEN

# 2. Check API is running
curl http://127.0.0.1:8000/ -v

# 3. Test endpoint directly
curl http://127.0.0.1:8000/api/v5/lifecycle/state \
  -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" -v

# 4. Check database connection
ls -la nifty200_paper.db
```

### Quotas Not Updating?

```bash
# 1. Restart application
docker-compose restart paper-trader

# 2. Verify database
sqlite3 nifty200_paper.db "SELECT COUNT(*) FROM trades;"

# 3. Check trade execution
curl http://127.0.0.1:8000/api/v5/paper-trades/quotas \
  -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | jq .
```

---

## 📚 Reference Guide

### Trading State Machine

```
START → ACTIVE → PAUSED ↔ ACTIVE → LOCKED → STOPPED
           ↓                            ↑
           └────────────────────────────┘
```

**States:**
- **ACTIVE**: Trading is enabled
- **PAUSED**: Manually paused (can resume)
- **LOCKED**: Auto-locked (quota exhausted, loss limit hit)
- **STOPPED**: End of session

### Daily Quotas

| Type | Daily Cap | Minimum Gap |
|------|-----------|-------------|
| Intraday | 5 | 15 minutes |
| Swing | 3 | 1 hour |
| Options | 8 | 5 minutes |
| **Total** | **16** | - |

**Limits:**
- Max loss: -25% (₹25,00,000)
- Max sector exposure: 25%
- Options only on: NIFTY, BANKNIFTY, FINNIFTY

### API Response Codes

```
200 OK              Request succeeded
400 Bad Request     Invalid parameters
401 Unauthorized    Missing/invalid token
403 Forbidden       Trading disabled
500 Server Error    Application error
```

---

## 🚀 Integration Examples

### Python Script

```python
import requests
import os
from dotenv import load_dotenv

load_dotenv()

API_URL = "http://127.0.0.1:8000"
TOKEN = os.getenv("PAPER_ADMIN_TOKEN")

def pause_if_loss_exceeds(limit_pct=-20):
    # Get quotas
    resp = requests.get(
        f"{API_URL}/api/v5/paper-trades/quotas",
        headers={"X-Admin-Token": TOKEN}
    )
    quotas = resp.json()
    
    # Check loss
    if quotas["max_drawdown_pct"] < limit_pct:
        # Pause trading
        requests.post(
            f"{API_URL}/api/v5/lifecycle/transition",
            json={
                "new_state": "paused",
                "reason": f"Loss limit {limit_pct}% exceeded"
            },
            headers={"X-Admin-Token": TOKEN}
        )
        print("⚠️ Trading paused due to loss limit")

pause_if_loss_exceeds()
```

### Cron Job

```bash
# Resume trading at market open (9:15 AM)
15 9 * * 1-5 cd /app && source trading_commands.sh && resume_trading "Market open"

# Check quotas every 30 minutes
*/30 9-15 * * 1-5 cd /app && source trading_commands.sh && check_quotas | mail -s "Quota Update" trader@example.com

# Stop trading at market close (3:30 PM)
30 15 * * 1-5 cd /app && source trading_commands.sh && stop_trading "Market close"
```

---

## ✅ Verification Checklist

Before trading, verify:

- [ ] `.env` file has `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`
- [ ] Telegram test message received in Telegram app
- [ ] `python3 trading_controller.py status` shows current state
- [ ] Dashboard accessible at http://127.0.0.1:8000/
- [ ] Admin token accepted (no 401 errors)
- [ ] All 16 daily quotas showing correctly
- [ ] Strategies showing in `/api/v5/strategies`

---

## 📞 Support & Next Steps

1. **Test Everything:** Run health_check and status_report
2. **Set Alerts:** Configure Telegram and test
3. **Paper Trade:** Start with small positions
4. **Monitor:** Use monitor_quotas for live tracking
5. **Document:** Keep trading journal of all trades

---

**Version:** Nifty 200 Paper Trader v7.0.9  
**Last Updated:** 2026-12-02  
**Features:** ✅ Telegram Alerts | ✅ Trading Controls | ✅ Dashboard | ✅ API
