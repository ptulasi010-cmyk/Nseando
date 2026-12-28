#!/usr/bin/env python3
"""
Telegram Trading Controller - Command-line interface for trading controls
Requires: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, PAPER_ADMIN_TOKEN in .env
"""

import os
import sys
import json
import argparse
import requests
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

# Load environment
load_dotenv()

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000")
ADMIN_TOKEN = os.getenv("PAPER_ADMIN_TOKEN")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")


class TradingController:
    """Control and monitor trading via API with Telegram alerts"""

    def __init__(self):
        if not ADMIN_TOKEN:
            raise ValueError("PAPER_ADMIN_TOKEN not set in .env")
        self.headers = {"X-Admin-Token": ADMIN_TOKEN, "Content-Type": "application/json"}
        self.telegram_enabled = bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)

    def send_telegram(self, message: str) -> bool:
        """Send alert to Telegram"""
        if not self.telegram_enabled:
            print("⚠️ Telegram not configured (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)")
            return False

        try:
            resp = requests.post(
                f"{BASE_URL}/api/v5/telegram/test",
                json={"message": message},
                headers=self.headers,
                timeout=5,
            )
            return resp.status_code == 200
        except Exception as e:
            print(f"❌ Telegram send failed: {e}")
            return False

    def get_status(self) -> dict:
        """Get current trading status"""
        try:
            resp = requests.get(
                f"{BASE_URL}/api/v5/lifecycle/state",
                headers=self.headers,
                timeout=5,
            )
            return resp.json() if resp.status_code == 200 else {}
        except Exception as e:
            print(f"❌ Status check failed: {e}")
            return {}

    def get_quotas(self) -> dict:
        """Get current trading quotas"""
        try:
            resp = requests.get(
                f"{BASE_URL}/api/v5/paper-trades/quotas",
                headers=self.headers,
                timeout=5,
            )
            return resp.json() if resp.status_code == 200 else {}
        except Exception as e:
            print(f"❌ Quota check failed: {e}")
            return {}

    def pause_trading(self, reason: str = "Manual pause") -> bool:
        """Pause all trading"""
        try:
            resp = requests.post(
                f"{BASE_URL}/api/v5/lifecycle/transition",
                json={"new_state": "paused", "reason": reason},
                headers=self.headers,
                timeout=5,
            )
            success = resp.status_code == 200
            if success:
                msg = f"⏸️ Trading PAUSED\n*Reason:* {reason}\n*Time:* {datetime.now().strftime('%H:%M:%S')}"
                self.send_telegram(msg)
                print("✅ Trading paused successfully")
            return success
        except Exception as e:
            print(f"❌ Pause failed: {e}")
            return False

    def resume_trading(self, reason: str = "Manual resume") -> bool:
        """Resume trading"""
        try:
            resp = requests.post(
                f"{BASE_URL}/api/v5/lifecycle/transition",
                json={"new_state": "active", "reason": reason},
                headers=self.headers,
                timeout=5,
            )
            success = resp.status_code == 200
            if success:
                msg = f"▶️ Trading RESUMED\n*Reason:* {reason}\n*Time:* {datetime.now().strftime('%H:%M:%S')}"
                self.send_telegram(msg)
                print("✅ Trading resumed successfully")
            return success
        except Exception as e:
            print(f"❌ Resume failed: {e}")
            return False

    def stop_trading(self, reason: str = "End of session") -> bool:
        """Stop trading (end of day)"""
        try:
            resp = requests.post(
                f"{BASE_URL}/api/v5/lifecycle/transition",
                json={"new_state": "stopped", "reason": reason},
                headers=self.headers,
                timeout=5,
            )
            success = resp.status_code == 200
            if success:
                msg = f"🛑 Trading STOPPED\n*Reason:* {reason}\n*Time:* {datetime.now().strftime('%H:%M:%S')}"
                self.send_telegram(msg)
                print("✅ Trading stopped successfully")
            return success
        except Exception as e:
            print(f"❌ Stop failed: {e}")
            return False

    def print_status_report(self) -> None:
        """Print formatted status report"""
        print("\n" + "=" * 70)
        print("📊 TRADING STATUS REPORT")
        print("=" * 70)

        # Get status
        status = self.get_status()
        if status:
            state = status.get("state", "UNKNOWN").upper()
            state_emoji = {
                "ACTIVE": "✅",
                "PAUSED": "⏸️",
                "LOCKED": "🔒",
                "STOPPED": "🛑",
            }.get(state, "❓")
            print(f"\n{state_emoji} Current State: {state}")
            last_trans = status.get("last_transition_at", "N/A")
            print(f"   Last Update: {last_trans}")

        # Get quotas
        quotas = self.get_quotas()
        if quotas:
            print(f"\n📈 Daily Trading Quotas:")
            print(f"   Intraday:  {quotas.get('intraday_used', 0)}/{quotas.get('intraday_cap', 5)}")
            print(f"   Swing:     {quotas.get('swing_used', 0)}/{quotas.get('swing_cap', 3)}")
            print(f"   Options:   {quotas.get('options_used', 0)}/{quotas.get('options_cap', 8)}")
            print(f"   TOTAL:     {quotas.get('total_used', 0)}/{quotas.get('total_cap', 16)}")

            pnl = quotas.get("daily_pnl", 0)
            pnl_emoji = "📈" if pnl > 0 else "📉"
            print(f"\n💰 Daily P&L: {pnl_emoji} ₹{pnl:.2f}")

            drawdown = quotas.get("max_drawdown_pct", 0)
            print(f"   Max Drawdown: {drawdown:.2f}%")

            can_trade = quotas.get("can_trade", False)
            trade_status = "✅ CAN TRADE" if can_trade else "❌ CANNOT TRADE"
            print(f"   Status: {trade_status}")
            if not can_trade:
                reason = quotas.get("blocking_reason", "Unknown")
                print(f"   Reason: {reason}")

        print("\n" + "=" * 70 + "\n")

    def monitor_loop(self, interval: int = 30) -> None:
        """Continuous monitoring mode"""
        import time

        try:
            print(f"📡 Monitoring mode (update every {interval}s, Ctrl+C to exit)")
            while True:
                self.print_status_report()
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n👋 Monitoring stopped")
            sys.exit(0)


def main():
    parser = argparse.ArgumentParser(
        description="🎮 Nifty 200 Paper Trader - Control Interface",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 trading_controller.py status              # Show current status
  python3 trading_controller.py pause               # Pause all trading
  python3 trading_controller.py resume              # Resume trading
  python3 trading_controller.py stop                # Stop trading (end of day)
  python3 trading_controller.py monitor --interval 60  # Monitor every 60s
  python3 trading_controller.py alert "Market closed"  # Send Telegram alert
        """,
    )

    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # Status command
    subparsers.add_parser("status", help="Show trading status and quotas")

    # Pause command
    pause_parser = subparsers.add_parser("pause", help="Pause trading")
    pause_parser.add_argument("--reason", default="Manual pause", help="Pause reason")

    # Resume command
    resume_parser = subparsers.add_parser("resume", help="Resume trading")
    resume_parser.add_argument("--reason", default="Manual resume", help="Resume reason")

    # Stop command
    stop_parser = subparsers.add_parser("stop", help="Stop trading")
    stop_parser.add_argument("--reason", default="End of session", help="Stop reason")

    # Monitor command
    monitor_parser = subparsers.add_parser("monitor", help="Continuous monitoring mode")
    monitor_parser.add_argument(
        "--interval",
        type=int,
        default=30,
        help="Update interval in seconds (default: 30)",
    )

    # Alert command
    alert_parser = subparsers.add_parser("alert", help="Send Telegram alert")
    alert_parser.add_argument("message", help="Message to send")

    args = parser.parse_args()

    try:
        controller = TradingController()

        if args.command == "status":
            controller.print_status_report()

        elif args.command == "pause":
            controller.pause_trading(args.reason)

        elif args.command == "resume":
            controller.resume_trading(args.reason)

        elif args.command == "stop":
            controller.stop_trading(args.reason)

        elif args.command == "monitor":
            controller.monitor_loop(args.interval)

        elif args.command == "alert":
            controller.send_telegram(args.message)
            print("✅ Alert sent to Telegram")

        else:
            parser.print_help()

    except Exception as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
