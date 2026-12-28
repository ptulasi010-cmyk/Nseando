#!/bin/bash
# TELEGRAM_QUICK_START.sh - Automated Telegram setup and test
# Run this script to set up Telegram alerts in 2 minutes

set -e

echo "╔════════════════════════════════════════════════════════════════════╗"
echo "║   🤖 Telegram Alerts Setup for Nifty 200 Paper Trader              ║"
echo "╚════════════════════════════════════════════════════════════════════╝"
echo ""

# Check if running from correct directory
if [ ! -f ".env" ]; then
    echo "❌ ERROR: .env file not found"
    echo "Please run this script from: /workspaces/Node709/app/"
    echo ""
    echo "cd /workspaces/Node709/app"
    echo "./../../TELEGRAM_QUICK_START.sh"
    exit 1
fi

echo "STEP 1: Telegram Bot Setup"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "1️⃣  Open Telegram and search for: @BotFather"
echo "2️⃣  Send: /start"
echo "3️⃣  Send: /newbot"
echo "4️⃣  Bot Name: Nifty200 Paper Trader"
echo "5️⃣  Bot Username: nifty200_trader_bot (must end with _bot)"
echo "6️⃣  Copy the TOKEN you receive (looks like: 123456:ABCDef...)"
echo ""
read -p "✓ Press Enter when you have the TOKEN" dummy
read -p "📝 Paste your BOT TOKEN here: " BOT_TOKEN

if [ -z "$BOT_TOKEN" ]; then
    echo "❌ Bot token is required!"
    exit 1
fi

echo ""
echo "STEP 2: Get Your Chat ID"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "1️⃣  Message your bot in Telegram (send any message)"
echo "2️⃣  Visit this URL in your browser:"
echo ""
echo "   https://api.telegram.org/bot${BOT_TOKEN}/getUpdates"
echo ""
echo "3️⃣  Look for this in the response:"
echo '   "id": YOUR_CHAT_ID'
echo ""
read -p "✓ Press Enter when you have the CHAT_ID" dummy
read -p "📝 Paste your CHAT_ID here: " CHAT_ID

if [ -z "$CHAT_ID" ]; then
    echo "❌ Chat ID is required!"
    exit 1
fi

echo ""
echo "STEP 3: Configure .env File"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# Check if already configured
if grep -q "^TELEGRAM_BOT_TOKEN=" .env 2>/dev/null; then
    echo "⚠️  Telegram already configured in .env"
    read -p "Overwrite existing configuration? (y/n): " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        echo "Cancelled. Using existing configuration."
    else
        # Remove existing lines
        sed -i '/^TELEGRAM_BOT_TOKEN=/d' .env
        sed -i '/^TELEGRAM_CHAT_ID=/d' .env
        echo "TELEGRAM_BOT_TOKEN=$BOT_TOKEN" >> .env
        echo "TELEGRAM_CHAT_ID=$CHAT_ID" >> .env
        echo "✅ Updated .env with new Telegram credentials"
    fi
else
    echo "TELEGRAM_BOT_TOKEN=$BOT_TOKEN" >> .env
    echo "TELEGRAM_CHAT_ID=$CHAT_ID" >> .env
    echo "✅ Added Telegram credentials to .env"
fi

echo ""
echo "STEP 4: Test Connection"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "🧪 Testing Telegram connection..."
echo ""

# Check if app is running
if ! curl -s http://127.0.0.1:8000/ > /dev/null 2>&1; then
    echo "⚠️  Warning: Application not running on port 8000"
    echo "Please start the app: docker-compose up -d"
    echo ""
fi

# Get admin token from .env
ADMIN_TOKEN=$(grep "^PAPER_ADMIN_TOKEN=" .env | cut -d= -f2)
if [ -z "$ADMIN_TOKEN" ]; then
    echo "❌ ERROR: PAPER_ADMIN_TOKEN not found in .env"
    exit 1
fi

# Test telegram
RESPONSE=$(curl -s -X POST http://127.0.0.1:8000/api/v5/telegram/test \
  -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "✅ Telegram connection successful!\n\nYour Nifty 200 Paper Trader is ready for alerts."}' 2>&1)

if echo "$RESPONSE" | grep -q "true\|200"; then
    echo "✅ Test message sent successfully!"
    echo ""
    echo "🔔 Check your Telegram chat - you should receive a test message"
    echo ""
else
    echo "⚠️  Response: $RESPONSE"
    echo ""
    echo "Troubleshooting:"
    echo "1. Verify PAPER_ADMIN_TOKEN in .env"
    echo "2. Check Application is running: curl http://127.0.0.1:8000/"
    echo "3. Verify TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env"
    exit 1
fi

echo ""
echo "STEP 5: Verify Setup"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "Testing CLI tool..."
python3 trading_controller.py status > /dev/null 2>&1
if [ $? -eq 0 ]; then
    echo "✅ Python CLI tool working"
else
    echo "⚠️  Python CLI tool check failed"
fi

echo "Testing bash commands..."
source trading_commands.sh > /dev/null 2>&1
if [ $? -eq 0 ]; then
    echo "✅ Bash commands sourced successfully"
else
    echo "⚠️  Bash commands check failed"
fi

echo ""
echo "╔════════════════════════════════════════════════════════════════════╗"
echo "║   ✅ SETUP COMPLETE!                                               ║"
echo "╚════════════════════════════════════════════════════════════════════╝"
echo ""
echo "📱 Your Telegram is now configured and receiving alerts!"
echo ""
echo "Quick Commands:"
echo "  python3 trading_controller.py status      # Show status"
echo "  python3 trading_controller.py pause       # Pause trading"
echo "  python3 trading_controller.py resume      # Resume trading"
echo "  python3 trading_controller.py monitor     # Monitor quotas"
echo ""
echo "Dashboard:"
echo "  http://127.0.0.1:8000/"
echo ""
echo "Documentation:"
echo "  - TELEGRAM_ALERTS_SETUP.md"
echo "  - TRADING_CONTROLS_GUIDE.md"
echo "  - QUICK_TELEGRAM_REFERENCE.txt"
echo ""
echo "🎯 Next: Run 'python3 trading_controller.py status' to verify!"
echo ""
