#!/bin/bash
# Telegram Alerts & Trading Controls - Quick Reference
# Source this file or copy commands directly

# Load environment
set -a
[ -f .env ] && source .env
set +a

# Colors for output
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"

print_header() {
    echo -e "\n${BLUE}════════════════════════════════════════════════════════════${NC}"
    echo -e "${BLUE}$1${NC}"
    echo -e "${BLUE}════════════════════════════════════════════════════════════${NC}\n"
}

check_token() {
    if [ -z "$PAPER_ADMIN_TOKEN" ]; then
        echo -e "${RED}❌ ERROR: PAPER_ADMIN_TOKEN not set in .env${NC}"
        exit 1
    fi
}

# 1. TEST TELEGRAM CONNECTION
test_telegram() {
    print_header "🧪 Testing Telegram Connection"
    check_token
    
    curl -X POST "$BASE_URL/api/v5/telegram/test" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" \
        -H "Content-Type: application/json" \
        -d '{
            "message": "✅ Test message from Nifty 200 Paper Trader\nTimestamp: '$(date)'",
            "timestamp": "'$(date -u +%Y-%m-%dT%H:%M:%SZ)'"
        }' | jq .
}

# 2. PAUSE TRADING
pause_trading() {
    local reason="${1:-Manual pause}"
    print_header "⏸️  Pausing Trading"
    check_token
    
    echo "Reason: $reason"
    curl -X POST "$BASE_URL/api/v5/lifecycle/transition" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" \
        -H "Content-Type: application/json" \
        -d '{
            "new_state": "paused",
            "reason": "'$reason'"
        }' | jq .
}

# 3. RESUME TRADING
resume_trading() {
    local reason="${1:-Manual resume}"
    print_header "▶️  Resuming Trading"
    check_token
    
    echo "Reason: $reason"
    curl -X POST "$BASE_URL/api/v5/lifecycle/transition" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" \
        -H "Content-Type: application/json" \
        -d '{
            "new_state": "active",
            "reason": "'$reason'"
        }' | jq .
}

# 4. STOP TRADING (END OF DAY)
stop_trading() {
    local reason="${1:-End of session}"
    print_header "🛑 Stopping Trading"
    check_token
    
    echo "Reason: $reason"
    curl -X POST "$BASE_URL/api/v5/lifecycle/transition" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" \
        -H "Content-Type: application/json" \
        -d '{
            "new_state": "stopped",
            "reason": "'$reason'"
        }' | jq .
}

# 5. CHECK TRADING STATUS
check_status() {
    print_header "📊 Trading Status"
    check_token
    
    curl -s "$BASE_URL/api/v5/lifecycle/state" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | jq .
}

# 6. CHECK TRADING QUOTAS
check_quotas() {
    print_header "📈 Daily Quotas & P&L"
    check_token
    
    curl -s "$BASE_URL/api/v5/paper-trades/quotas" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | jq .
}

# 7. GET DAILY SUMMARY
get_daily_summary() {
    local date="${1:-$(date +%Y-%m-%d)}"
    print_header "📋 Daily Summary for $date"
    check_token
    
    curl -X POST "$BASE_URL/api/v5/reports/daily-summary" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" \
        -H "Content-Type: application/json" \
        -d '{"date": "'$date'"}' | jq .
}

# 8. SEND CUSTOM ALERT
send_alert() {
    local message="${1:-Custom alert from Nifty 200 Paper Trader}"
    print_header "📢 Sending Custom Alert"
    check_token
    
    echo "Message: $message"
    curl -X POST "$BASE_URL/api/v5/telegram/test" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" \
        -H "Content-Type: application/json" \
        -d '{"message": "'$message'"}' | jq .
}

# 9. MONITOR QUOTAS (CONTINUOUS)
monitor_quotas() {
    local interval="${1:-30}"
    print_header "📡 Monitoring Quotas (every ${interval}s)"
    check_token
    
    echo "Press Ctrl+C to stop monitoring..."
    sleep 2
    
    while true; do
        clear
        echo -e "${BLUE}📡 Nifty 200 Paper Trader - Live Monitor${NC}"
        echo -e "Updated: $(date +%H:%M:%S)\n"
        
        curl -s "$BASE_URL/api/v5/paper-trades/quotas" \
            -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | jq '{
                state: .state,
                intraday: "\(.intraday_used)/\(.intraday_cap)",
                swing: "\(.swing_used)/\(.swing_cap)",
                options: "\(.options_used)/\(.options_cap)",
                total: "\(.total_used)/\(.total_cap)",
                daily_pnl: .daily_pnl,
                max_drawdown_pct: .max_drawdown_pct,
                can_trade: .can_trade,
                blocking_reason: .blocking_reason
            }'
        
        sleep "$interval"
    done
}

# 10. HEALTH CHECK
health_check() {
    print_header "🏥 Health Check"
    
    echo -n "API Response: "
    if curl -s -o /dev/null -w "%{http_code}" "$BASE_URL/" | grep -q 200; then
        echo -e "${GREEN}✅ OK${NC}"
    else
        echo -e "${RED}❌ FAILED${NC}"
        return 1
    fi
    
    echo -n "Admin Auth: "
    if curl -s -o /dev/null -w "%{http_code}" \
        "$BASE_URL/api/v5/lifecycle/state" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | grep -q 200; then
        echo -e "${GREEN}✅ OK${NC}"
    else
        echo -e "${RED}❌ FAILED (check PAPER_ADMIN_TOKEN)${NC}"
        return 1
    fi
    
    echo -n "Telegram Config: "
    if [ -n "$TELEGRAM_BOT_TOKEN" ] && [ -n "$TELEGRAM_CHAT_ID" ]; then
        echo -e "${GREEN}✅ CONFIGURED${NC}"
    else
        echo -e "${YELLOW}⚠️  NOT CONFIGURED${NC}"
    fi
}

# 11. FORMATTED STATUS REPORT
status_report() {
    print_header "📊 Complete Status Report"
    check_token
    
    # Get status
    echo -e "${YELLOW}Trading State:${NC}"
    curl -s "$BASE_URL/api/v5/lifecycle/state" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | jq '{state, last_transition_at}'
    
    # Get quotas
    echo -e "\n${YELLOW}Quotas & P&L:${NC}"
    curl -s "$BASE_URL/api/v5/paper-trades/quotas" \
        -H "X-Admin-Token: $PAPER_ADMIN_TOKEN" | jq '{
            intraday: "\(.intraday_used)/\(.intraday_cap)",
            swing: "\(.swing_used)/\(.swing_cap)",
            options: "\(.options_used)/\(.options_cap)",
            total: "\(.total_used)/\(.total_cap)",
            daily_pnl,
            max_drawdown_pct,
            can_trade,
            blocking_reason
        }'
}

# USAGE
if [ "$#" -eq 0 ]; then
    cat << 'EOF'

🎮 Nifty 200 Paper Trader - Control Commands
══════════════════════════════════════════════════════

SOURCE THIS FILE:
  source trading_commands.sh

AVAILABLE COMMANDS:

🔧 Configuration:
  health_check                        Check API & Telegram connection
  test_telegram                       Send test message to Telegram

📊 Status & Monitoring:
  check_status                        Show current trading state
  check_quotas                        Show daily quotas and P&L
  status_report                       Complete formatted report
  get_daily_summary [DATE]            Get trades for specific date
  monitor_quotas [INTERVAL]           Live monitor (default 30s)

🎮 Trading Controls:
  pause_trading [REASON]              Pause all trading
  resume_trading [REASON]             Resume trading
  stop_trading [REASON]               Stop trading (end of day)
  send_alert "MESSAGE"                Send custom Telegram alert

EXAMPLES:
  source trading_commands.sh
  status_report
  pause_trading "Taking a break"
  monitor_quotas 60
  send_alert "🎯 Important: Check portfolio"
  get_daily_summary 2026-12-02

EOF
else
    # Execute command
    "$@"
fi
