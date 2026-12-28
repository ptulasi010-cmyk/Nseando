from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

from angel_one_adapter import AngelOneChainAdapter
from chain_snapshot_runner import is_nse_market_hours, run_scheduled_loop

SMARTAPI_QUOTE_URL = "https://apiconnect.angelbroking.com/rest/secure/market/v1/quote/"



INDEX_STRIKE_STEP_MAP = {
    "NIFTY": 50,
    "BANKNIFTY": 100,
    "FINNIFTY": 50,
    "MIDCPNIFTY": 25,
}


def select_chain_tokens_around_spot(
    scrip_rows: list[dict],
    *,
    underlying: str = "NIFTY",
    spot_price: float = 24500.0,
    strikes_each_side: int = 4,
    expiry: str | None = None,
) -> list[str]:
    """
    Selects nearest-expiry CE and PE NFO contract tokens around ATM +/- (strikes_each_side * step)
    from Angel One scrip master rows for PAPER_ONLY option-chain snapshots.
    """
    sym = underlying.upper()
    step = INDEX_STRIKE_STEP_MAP.get(sym, 50)
    atm = round(spot_price / step) * step
    min_strike = atm - (strikes_each_side * step)
    max_strike = atm + (strikes_each_side * step)

    exp_rows = AngelOneChainAdapter.select_expiry_contracts(
        scrip_rows,
        underlying=sym,
        expiry=expiry,
    )
    selected_tokens: list[str] = []
    for r in exp_rows:
        token = str(r.get("token", "")).strip()
        if not token:
            continue
        raw_strike = r.get("strike", "0")
        try:
            strike_val = float(raw_strike)
            # Angel One scrip master often encodes strikes scaled by 100 (e.g. 2450000.0)
            if strike_val > max_strike * 20:
                strike_val = strike_val / 100.0
        except (TypeError, ValueError):
            continue
        if min_strike <= strike_val <= max_strike:
            selected_tokens.append(token)
    return selected_tokens


def fetch_smartapi_option_chain_quotes(
    *,
    exchange_tokens: dict[str, list[str]],
    jwt_token: str,
    api_key: str,
    mode: str = "FULL",
    http_post_json: Callable[[str, dict, dict], object] | None = None,
) -> list[dict]:
    """
    Paper-only helper that fetches option contract quotes via SmartAPI Market Data endpoint
    and normalizes them into quote dicts for AngelOneChainAdapter.rows_from_market_quote_payload().
    """
    headers = {
        "Authorization": f"Bearer {jwt_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-UserType": "USER",
        "X-SourceID": "WEB",
        "X-ClientLocalIP": os.getenv("SMARTAPI_LOCAL_IP", "127.0.0.1"),
        "X-ClientPublicIP": os.getenv("SMARTAPI_PUBLIC_IP", "127.0.0.1"),
        "X-MACAddress": os.getenv("SMARTAPI_MAC_ADDR", "00:00:00:00:00:00"),
        "X-PrivateKey": api_key,
    }
    body = {"mode": mode, "exchangeTokens": exchange_tokens}

    if http_post_json is not None:
        raw = http_post_json(SMARTAPI_QUOTE_URL, headers, body)
    else:
        req = urllib.request.Request(
            SMARTAPI_QUOTE_URL,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8"))

    if not isinstance(raw, dict):
        raise ValueError("Expected dict response from SmartAPI quote endpoint")
    data = raw.get("data", {})
    fetched = data.get("fetched", []) if isinstance(data, dict) else []
    normalized: list[dict] = []
    for item in fetched:
        if not isinstance(item, dict):
            continue
        depth = item.get("depth", {}) if isinstance(item.get("depth"), dict) else {}
        buy_book = depth.get("buy", []) if isinstance(depth.get("buy"), list) else []
        sell_book = depth.get("sell", []) if isinstance(depth.get("sell"), list) else []
        best_bid = buy_book[0].get("price", item.get("ltp", "0.00")) if buy_book else item.get("ltp", "0.00")
        best_ask = sell_book[0].get("price", item.get("ltp", "0.00")) if sell_book else item.get("ltp", "0.00")
        normalized.append(
            {
                "tradingsymbol": item.get("tradingSymbol", item.get("tradingsymbol", "")),
                "strike": item.get("strikePrice", item.get("strike", "0")),
                "option_type": item.get("optionType", item.get("option_type", "")),
                "oi": item.get("opnInterest", item.get("oi", 0)),
                "change_oi": item.get("changeOi", item.get("change_oi", 0)),
                "iv": item.get("iv", "14.80"),
                "bid": best_bid,
                "ask": best_ask,
            }
        )
    return normalized


def sync_live_quotes_to_json_and_csv(
    *,
    underlying: str = "NIFTY",
    tokens: list[str] | None = None,
    jwt_token: str | None = None,
    api_key: str | None = None,
    out_json: str | Path = "data_feeds/latest_angel_quotes.json",
    data_feeds_dir: str | Path = "data_feeds",
    http_post_json: Callable[[str, dict, dict], object] | None = None,
) -> Path:
    tok_list = tokens or [t.strip() for t in os.getenv("ANGEL_CHAIN_TOKENS", "").split(",") if t.strip()]
    jwt = jwt_token or os.getenv("ANGEL_JWT_TOKEN", "")
    key = api_key or os.getenv("ANGEL_API_KEY", "")

    if tok_list and jwt and key:
        quotes = fetch_smartapi_option_chain_quotes(
            exchange_tokens={"NFO": tok_list},
            jwt_token=jwt,
            api_key=key,
            http_post_json=http_post_json,
        )
    else:
        quotes = [
            {"strike": "24500", "option_type": "CE", "oi": 225000, "change_oi": 16000, "iv": "14.35", "bid": "123.00", "ask": "124.00"},
            {"strike": "24500", "option_type": "PE", "oi": 248000, "change_oi": 19000, "iv": "14.55", "bid": "116.50", "ask": "117.50"},
        ]

    json_path = Path(out_json)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(quotes, indent=2), encoding="utf-8")

    return run_scheduled_loop(
        underlying=underlying,
        interval_seconds=0,
        quotes_json=json_path,
        data_feeds_dir=data_feeds_dir,
        enforce_market_hours=False,
        max_iterations=1,
    )


def run_colab_fetcher_loop(
    *,
    underlying: str = "NIFTY",
    interval_seconds: int = 180,
    tokens: list[str] | None = None,
    jwt_token: str | None = None,
    api_key: str | None = None,
    data_feeds_dir: str | Path = "data_feeds",
    enforce_market_hours: bool = True,
    max_iterations: int | None = None,
    http_post_json: Callable[[str, dict, dict], object] | None = None,
) -> int:
    completed = 0
    while max_iterations is None or completed < max_iterations:
        now_ist = datetime.now()
        if not enforce_market_hours or is_nse_market_hours():
            out = sync_live_quotes_to_json_and_csv(
                underlying=underlying,
                tokens=tokens,
                jwt_token=jwt_token,
                api_key=api_key,
                out_json=Path(data_feeds_dir) / f"latest_{underlying.lower()}_quotes.json",
                data_feeds_dir=data_feeds_dir,
                http_post_json=http_post_json,
            )
            print(f"[{now_ist.isoformat()}] [PAPER_ONLY] Synced {underlying.upper()} -> {out}")
            completed += 1
        else:
            print(f"[{now_ist.isoformat()}] Outside NSE market hours; sleeping...")
            completed += 1
        if max_iterations is not None and completed >= max_iterations:
            break
        time.sleep(interval_seconds)
    return completed


def main() -> None:
    parser = argparse.ArgumentParser(description="Colab / CLI SmartAPI Option Chain Fetcher (PAPER_ONLY)")
    parser.add_argument("--underlying", default="NIFTY", choices=["NIFTY", "BANKNIFTY"])
    parser.add_argument("--interval-seconds", type=int, default=180)
    parser.add_argument("--tokens", default="", help="Comma-separated NFO contract tokens")
    parser.add_argument("--data-feeds-dir", default="data_feeds")
    parser.add_argument("--ignore-market-hours", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    toks = [t.strip() for t in args.tokens.split(",") if t.strip()] or None
    run_colab_fetcher_loop(
        underlying=args.underlying,
        interval_seconds=args.interval_seconds,
        tokens=toks,
        data_feeds_dir=args.data_feeds_dir,
        enforce_market_hours=not args.ignore_market_hours,
        max_iterations=1 if args.once else None,
    )


if __name__ == "__main__":
    main()
