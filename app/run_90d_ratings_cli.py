#!/usr/bin/env python3
"""
CLI runner to evaluate all 19 strategies over a trailing 90-day OHLCV CSV,
identify the highest-winning strategy, explain Day 1 -> Day 90 winning/losing conditions
with win/loss percentages and 1-to-5 ratings, and optionally push the leaderboard to Telegram.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from backtest_engine import load_ohlcv_csv
from strategy_90d_evaluator import evaluate_90d_strategy_leaderboard
from telegram_notifier import TelegramPaperNotifier


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate 90-day strategy win/loss ratings and conditions.")
    parser.add_argument("--symbol", required=True, help="NSE symbol, e.g. RELIANCE")
    parser.add_argument("--csv", required=True, help="Path to 90-day OHLCV CSV file")
    parser.add_argument("--lookback", type=int, default=20, help="Lookback bars for indicator context")
    parser.add_argument("--telegram", action="store_true", help="Send top-5 leaderboard to Telegram")
    parser.add_argument("--json-out", default="", help="Optional output path for full JSON report")
    args = parser.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.is_file():
        print(f"[ERROR] CSV not found: {csv_path}", file=sys.stderr)
        return 1

    bars = load_ohlcv_csv(csv_path)
    report = evaluate_90d_strategy_leaderboard(
        symbol=args.symbol.strip().upper(),
        bars=bars,
        lookback=args.lookback,
        notifier=TelegramPaperNotifier(),
        notify_telegram=args.telegram,
    )

    winner = report.get("highest_winning_strategy")
    print(f"=== 90-DAY STRATEGY LEADERBOARD: {report['symbol']} ({report['label']}) ===")
    if winner:
        print(
            f"Winner: {winner['strategy_id']} ({winner['name']}) | "
            f"Win: {winner['win_rate_pct']}% | Loss: {winner['loss_rate_pct']}% | "
            f"Rating: {winner['rating_out_of_5']}/5 ({winner['rating_tier']}) | Net: INR {winner['net_pnl_inr']}"
        )
        print("Winning Condition (Day 1 -> Day 90):", winner["winning_condition_1_to_90d"])
        print("Losing Condition (Day 1 -> Day 90):", winner["losing_condition_1_to_90d"])
    else:
        print("No strategy trades triggered in window.")

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"[OK] Saved full report to {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
