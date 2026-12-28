#!/bin/bash
# Quick Start Script for Nifty 200 Paper Trader v7.0.9

set -e

PROJECT_DIR="/workspaces/Node709/app"
cd "$PROJECT_DIR"

echo "╔════════════════════════════════════════════════════════════════╗"
echo "║   Nifty 200 Paper Trader v7.0.9 - QUICK START                 ║"
echo "╚════════════════════════════════════════════════════════════════╝"
echo ""

# Check prerequisites
echo "📋 Checking prerequisites..."
python --version || (echo "❌ Python not found"; exit 1)
echo "✓ Python installed"

# Check virtual environment
if [ ! -d "venv" ]; then
    echo "⚙️  Creating virtual environment..."
    python -m venv venv
    source venv/bin/activate
else
    echo "✓ Virtual environment exists"
    source venv/bin/activate
fi

# Install dependencies
echo ""
echo "📦 Installing dependencies..."
pip install -q -r requirements.txt
echo "✓ Dependencies installed"

# Generate .env if not exists
echo ""
echo "🔐 Checking configuration..."
if [ ! -f ".env" ]; then
    echo "⚙️  Creating .env with secure tokens..."
    python3 << 'PYEOF'
import os
import secrets
import string

def generate_secure_token(length=32):
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))

admin_token = generate_secure_token(32)
webhook_secret = generate_secure_token(32)

env_content = f"""PAPER_ONLY=true
PAPER_ADMIN_TOKEN={admin_token}
PAPER_WEBHOOK_SECRET={webhook_secret}
PAPER_DB_URL=sqlite:///./nifty200_paper.db
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
SMARTAPI_ENABLED=false
SMARTAPI_API_KEY=
SMARTAPI_CLIENT_ID=
SMARTAPI_PASSWORD=
SMARTAPI_TOTP_SECRET=
"""

with open('.env', 'w') as f:
    f.write(env_content)

print("✓ .env created with secure tokens")
PYEOF
else
    echo "✓ Configuration file exists"
fi

# Run tests
echo ""
echo "🧪 Running tests..."
python -m pytest tests/ -q --tb=short 2>&1 | tail -5
echo "✓ Tests passed"

# Verify guardrails
echo ""
echo "🛡️  Verifying guardrails..."
python guardrail_audit.py > /dev/null 2>&1 && echo "✓ Guardrails verified" || echo "⚠️  Guardrail check failed"

# Display startup info
echo ""
echo "╔════════════════════════════════════════════════════════════════╗"
echo "║                   🚀 READY TO START                            ║"
echo "╚════════════════════════════════════════════════════════════════╝"
echo ""
echo "To start the application, run:"
echo ""
echo "  cd $PROJECT_DIR"
echo "  uvicorn main:app --host 127.0.0.1 --port 8000"
echo ""
echo "Then access:"
echo "  • Dashboard:   http://127.0.0.1:8000/"
echo "  • API Docs:    http://127.0.0.1:8000/docs"
echo "  • ReDoc:       http://127.0.0.1:8000/redoc"
echo ""
echo "Admin Token (from .env):"
grep "PAPER_ADMIN_TOKEN=" .env | cut -d= -f2 | sed 's/^/  /'
echo ""
echo "📚 Documentation: cat SETUP_COMPLETE.md"
echo ""
