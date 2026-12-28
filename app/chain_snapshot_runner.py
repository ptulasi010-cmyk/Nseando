from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from angel_one_adapter import AngelOneChainAdapter

IST = ZoneInfo("Asia/Kolkata")
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)


def is_nse_market_hours(now_ist: datetime | None = None) -> bool:
    dt = now_ist or datetime.now(IST)
    if dt.weekday() >= 5:
        return False
    t = dt.time()
    return MARKET_OPEN <= t <= MARKET_CLOSE


def load_quotes_from_json(json_path: str | Path) -> list[dict]:
    payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("quotes"), list):
        return [row for row in payload["quotes"] if isinstance(row, dict)]
    raise ValueError("Expected list of quote dicts or {'quotes': [...]} JSON payload")


def run_snapshot_once(
    *,
    underlying: str = "NIFTY",
    quotes_json: str | Path | None = None,
    data_feeds_dir: str | Path = "data_feeds",
    adapter: AngelOneChainAdapter | None = None,
) -> Path:
    adp = adapter or AngelOneChainAdapter()
    if quotes_json is not None:
        quotes = load_quotes_from_json(quotes_json)
    else:
        quotes = [
            {"strike": "24500", "option_type": "CE", "oi": 220000, "change_oi": 15000, "iv": "14.40", "bid": "122.00", "ask": "123.00"},
            {"strike": "24500", "option_type": "PE", "oi": 240000, "change_oi": 18000, "iv": "14.60", "bid": "116.00", "ask": "117.00"},
        ]
    return adp.save_option_chain_snapshot(
        quotes=quotes,
        underlying=underlying.upper(),
        data_feeds_dir=data_feeds_dir,
    )


def run_scheduled_loop(
    *,
    underlying: str = "NIFTY",
    interval_seconds: int = 180,
    quotes_json: str | Path | None = None,
    data_feeds_dir: str | Path = "data_feeds",
    enforce_market_hours: bool = True,
    max_iterations: int | None = None,
) -> int:
    completed = 0
    while max_iterations is None or completed < max_iterations:
        now_ist = datetime.now(IST)
        if not enforce_market_hours or is_nse_market_hours(now_ist):
            out = run_snapshot_once(
                underlying=underlying,
                quotes_json=quotes_json,
                data_feeds_dir=data_feeds_dir,
            )
            print(f"[{now_ist.isoformat()}] [PAPER_ONLY] Saved {underlying.upper()} snapshot -> {out}")
            completed += 1
        else:
            print(f"[{now_ist.isoformat()}] Outside NSE market hours (09:15-15:30 IST); waiting...")
            completed += 1
        if max_iterations is not None and completed >= max_iterations:
            break
        time.sleep(interval_seconds)
    return completed


def main() -> None:
    parser = argparse.ArgumentParser(description="Nifty 200 Paper Trader v5.5 Option Chain Snapshot Runner (PAPER_ONLY)")
    parser.add_argument("--underlying", default="NIFTY", choices=["NIFTY", "BANKNIFTY"])
    parser.add_argument("--interval-seconds", type=int, default=180, help="Refresh interval in seconds (default: 180 = 3 min)")
    parser.add_argument("--quotes-json", default=None, help="Path to normalized quote JSON payload")
    parser.add_argument("--data-feeds-dir", default="data_feeds", help="Target directory for CSV snapshots")
    parser.add_argument("--ignore-market-hours", action="store_true", help="Run immediately even outside 09:15-15:30 IST")
    parser.add_argument("--once", action="store_true", help="Run a single snapshot cycle and exit")
    args = parser.parse_args()

    run_scheduled_loop(
        underlying=args.underlying,
        interval_seconds=args.interval_seconds,
        quotes_json=args.quotes_json,
        data_feeds_dir=args.data_feeds_dir,
        enforce_market_hours=not args.ignore_market_hours,
        max_iterations=1 if args.once else None,
    )


if __name__ == "__main__":
    main()
