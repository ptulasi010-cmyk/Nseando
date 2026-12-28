#!/usr/bin/env python3
"""
One-command Angel One SmartAPI 90-day intraday candle fetcher + 19-strategy 90d ratings
+ UnifiedStockSelector + Telegram alert runner (PAPER_ONLY).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from angel_one_adapter import AngelOneChainAdapter
from backtest_engine import OhlcvBar
from instrument_master import build_equity_token_map, load_instrument_master
from nifty200_universe import NIFTY_200_SYMBOLS
from strategy_90d_evaluator import evaluate_90d_strategy_leaderboard
from telegram_notifier import TelegramPaperNotifier
from unified_stock_selector import UnifiedStockSelector

IST = ZoneInfo("Asia/Kolkata")
SMARTAPI_HIST_URL = "https://apiconnect.angelbroking.com/rest/secure/market/v1/getCandleData"
SMARTAPI_LOGIN_URL = "https://apiconnect.angelbroking.com/rest/auth/angelbroking/user/v1/loginByPassword"


def generate_totp(secret: str, timestamp: float | None = None) -> str:
    """RFC 6238 TOTP generator using stdlib only (no external pyotp dependency required)."""
    import base64
    import hashlib
    import hmac
    import struct

    clean_secret = secret.strip().replace(" ", "").upper()
    pad = (-len(clean_secret)) % 8
    key = base64.b32decode(clean_secret + ("=" * pad), casefold=True)
    counter = int((timestamp if timestamp is not None else time.time()) // 30)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def smartapi_login_jwt(
    *,
    api_key: str,
    client_code: str,
    password: str,
    totp_secret: str,
    http_post_json: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
) -> str:
    otp = generate_totp(totp_secret)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00",
        "X-PrivateKey": api_key,
    }
    body = {"clientcode": client_code, "password": password, "totp": otp}
    if http_post_json is not None:
        resp = http_post_json(SMARTAPI_LOGIN_URL, body, headers)
    else:
        req = urllib.request.Request(
            SMARTAPI_LOGIN_URL,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            resp = json.loads(r.read().decode("utf-8"))
    jwt_token = ((resp.get("data") or {}).get("jwtToken") or "").strip()
    if not jwt_token:
        raise RuntimeError(f"SmartAPI login failed: {resp.get('message') or resp}")
    return jwt_token


def fetch_symbol_90d_candles(
    *,
    symbol: str,
    symbol_token: str,
    api_key: str,
    jwt_token: str,
    interval: str = "FIFTEEN_MINUTE",
    days: int = 90,
    now_ist: datetime | None = None,
    http_post_json: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
) -> list[OhlcvBar]:
    end_dt = (now_ist or datetime.now(IST)).astimezone(IST)
    start_dt = end_dt - timedelta(days=days)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {jwt_token}",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": "127.0.0.1",
        "X-ClientPublicIP": "127.0.0.1",
        "X-MACAddress": "00:00:00:00:00:00",
        "X-PrivateKey": api_key,
    }

    # Fetch in 30-day chunks to stay well within SmartAPI per-call candle limits
    raw_rows: list[list[Any]] = []
    cursor = start_dt
    while cursor < end_dt:
        chunk_end = min(end_dt, cursor + timedelta(days=30))
        payload = {
            "exchange": "NSE",
            "symboltoken": str(symbol_token),
            "interval": interval,
            "fromdate": cursor.strftime("%Y-%m-%d 09:15"),
            "todate": chunk_end.strftime("%Y-%m-%d 15:30"),
        }
        if http_post_json is not None:
            resp = http_post_json(SMARTAPI_HIST_URL, payload, headers)
        else:
            req = urllib.request.Request(
                SMARTAPI_HIST_URL,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                resp = json.loads(r.read().decode("utf-8"))
        rows = resp.get("data") or []
        if isinstance(rows, list):
            raw_rows.extend(rows)
        cursor = chunk_end + timedelta(minutes=1)

    dedup: dict[datetime, OhlcvBar] = {}
    for row in raw_rows:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        dt = datetime.fromisoformat(str(row[0]).strip())
        dt = dt.replace(tzinfo=IST) if dt.tzinfo is None else dt.astimezone(IST)
        t = dt.timetz().replace(tzinfo=None)
        if not (datetime.strptime("09:15", "%H:%M").time() <= t < datetime.strptime("15:30", "%H:%M").time()):
            continue
        dedup[dt] = OhlcvBar(
            ts=dt,
            open=Decimal(str(row[1])),
            high=Decimal(str(row[2])),
            low=Decimal(str(row[3])),
            close=Decimal(str(row[4])),
            volume=int(float(row[5])),
            data_source="REAL_ANGEL_ONE_HIST",
        )
    return [dedup[k] for k in sorted(dedup.keys())]


def save_bars_csv(bars: list[OhlcvBar], out_csv: Path) -> None:
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["timestamp", "open", "high", "low", "close", "volume", "data_source"])
        for b in bars:
            writer.writerow([b.ts.isoformat(), str(b.open), str(b.high), str(b.low), str(b.close), b.volume, b.data_source])


def run_watchlist_90d_pipeline(
    *,
    symbols: list[str],
    scrip_rows: list[dict[str, Any]],
    api_key: str,
    jwt_token: str,
    interval: str = "FIFTEEN_MINUTE",
    days: int = 90,
    out_dir: Path = Path("reports/angel_90d"),
    notifier: TelegramPaperNotifier | None = None,
    notify_telegram: bool = False,
    require_news: bool = False,
    require_band_screener: bool = False,
    require_alpha_gate: bool = False,
    min_90d_trades: int = 1,
    min_90d_win_rate: float = 0.45,
    min_90d_profit_factor: float = 1.0,
    http_post_json: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    norm_syms = [s.strip().upper() for s in symbols if s.strip()]
    token_map, token_problems = build_equity_token_map(norm_syms, scrip_rows)
    if token_problems:
        raise ValueError(f"Instrument master token mapping failed closed: {token_problems}")

    tg = notifier or TelegramPaperNotifier()
    candles_by_symbol: dict[str, list[dict[str, Any]]] = {}
    ratings_by_symbol: dict[str, Any] = {}

    for sym in norm_syms:
        bars = fetch_symbol_90d_candles(
            symbol=sym,
            symbol_token=token_map[sym],
            api_key=api_key,
            jwt_token=jwt_token,
            interval=interval,
            days=days,
            http_post_json=http_post_json,
        )
        if not bars:
            continue
        save_bars_csv(bars, out_dir / f"{sym}_90d_real.csv")
        candles_by_symbol[sym] = [
            {
                "ts": b.ts.isoformat(),
                "open": str(b.open),
                "high": str(b.high),
                "low": str(b.low),
                "close": str(b.close),
                "volume": b.volume,
                "data_source": b.data_source,
            }
            for b in bars
        ]
        ratings_by_symbol[sym] = evaluate_90d_strategy_leaderboard(
            symbol=sym,
            bars=bars,
            lookback=20,
            notifier=tg,
            notify_telegram=notify_telegram,
        )

    selector = UnifiedStockSelector(notifier=tg)
    unified_report = selector.select_stocks(
        candles_by_symbol=candles_by_symbol,
        require_news=require_news,
        require_band_screener=require_band_screener,
        require_alpha_gate=require_alpha_gate,
        min_90d_trades=min_90d_trades,
        min_90d_win_rate=min_90d_win_rate,
        min_90d_profit_factor=min_90d_profit_factor,
        data_source_label="REAL_ANGEL_ONE_HIST",
        notify_telegram=notify_telegram,
    )

    combined = {
        "mode": "PAPER_ONLY",
        "data_source": "REAL_ANGEL_ONE_HIST",
        "symbols_evaluated": list(candles_by_symbol.keys()),
        "ratings_90d_by_symbol": ratings_by_symbol,
        "unified_selection": unified_report,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "combined_90d_watchlist_report.json").write_text(
        json.dumps(combined, indent=2), encoding="utf-8"
    )
    return combined


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch 90d Angel One SmartAPI candles for NIFTY 200 watchlist and run 90d ratings + UnifiedStockSelector."
    )
    parser.add_argument(
        "--symbols",
        default="RELIANCE,TCS,INFY,HDFCBANK,ICICIBANK,SBIN,TATAMOTORS,SUNPHARMA",
        help="Comma-separated NSE symbols or ALL_NIFTY200",
    )
    parser.add_argument(
        "--scrip-master",
        default="",
        help="Optional local path to OpenAPIScripMaster.json (downloads from Angel One if omitted)",
    )
    parser.add_argument("--interval", default="FIFTEEN_MINUTE", help="SmartAPI candle interval (default FIFTEEN_MINUTE)")
    parser.add_argument("--days", type=int, default=90, help="Trailing calendar days (default 90)")
    parser.add_argument("--out-dir", default="reports/angel_90d", help="Directory for CSVs and JSON output")
    parser.add_argument("--telegram", action="store_true", help="Send 90d leaderboard and unified picks to Telegram")
    parser.add_argument("--require-news", action="store_true", help="Require global/local news match")
    parser.add_argument("--require-band-screener", action="store_true", help="Require +/-3% to 6% band mover match")
    parser.add_argument("--require-alpha-gate", action="store_true", help="Require post-09:30 alpha block gate")
    args = parser.parse_args()

    api_key = os.getenv("ANGEL_API_KEY", "").strip()
    client_code = os.getenv("ANGEL_CLIENT_CODE", "").strip()
    password = os.getenv("ANGEL_PASSWORD", "").strip()
    totp_secret = os.getenv("ANGEL_TOTP_SECRET", "").strip()
    if not all([api_key, client_code, password, totp_secret]):
        print(
            "[ERROR] Set ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PASSWORD, and ANGEL_TOTP_SECRET in .env",
            file=sys.stderr,
        )
        return 1

    symbols = (
        list(NIFTY_200_SYMBOLS)
        if args.symbols.strip().upper() == "ALL_NIFTY200"
        else [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    )

    if args.scrip_master:
        scrip_rows = load_instrument_master(args.scrip_master)
    else:
        scrip_rows = AngelOneChainAdapter().fetch_scrip_master()

    jwt_token = smartapi_login_jwt(
        api_key=api_key,
        client_code=client_code,
        password=password,
        totp_secret=totp_secret,
    )

    report = run_watchlist_90d_pipeline(
        symbols=symbols,
        scrip_rows=scrip_rows,
        api_key=api_key,
        jwt_token=jwt_token,
        interval=args.interval,
        days=args.days,
        out_dir=Path(args.out_dir),
        notify_telegram=args.telegram,
        require_news=args.require_news,
        require_band_screener=args.require_band_screener,
        require_alpha_gate=args.require_alpha_gate,
    )
    print(
        f"[OK] Evaluated {len(report['symbols_evaluated'])} symbols | "
        f"Unified picks: {report['unified_selection']['selected_count']} | "
        f"Saved to {args.out_dir}/combined_90d_watchlist_report.json"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
