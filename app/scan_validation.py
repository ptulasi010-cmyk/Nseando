"""
Input validation for the bar-scan endpoint. Pure functions, no web framework dependency.
Every candle is checked before any strategy sees it. Malformed input raises ValueError.
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_SCAN_CANDLES = 500
MAX_SYMBOL_LENGTH = 20
_SYMBOL_RE = re.compile(r"^[A-Z0-9&\-]{1,%d}$" % MAX_SYMBOL_LENGTH)
_PRICE_FIELDS = ("open", "high", "low", "close")


def _positive_decimal(raw: Any, field: str) -> Decimal:
    if isinstance(raw, bool) or raw is None:
        raise ValueError(f"{field} must be a number")
    try:
        d = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc
    if not d.is_finite() or d <= 0:
        raise ValueError(f"{field} must be a finite positive number")
    return d


def validate_symbol(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("symbol must be a string")
    sym = raw.strip().upper()
    if not _SYMBOL_RE.match(sym):
        raise ValueError("symbol has invalid characters or length")
    return sym


def validate_breadth(raw: Any) -> Decimal:
    d = _positive_decimal(raw, "breadth_adv_dec_ratio")
    if d < Decimal("0.10") or d > Decimal("10"):
        raise ValueError("breadth_adv_dec_ratio must be between 0.10 and 10")
    return d


def validate_scan_candles(candles: Any) -> list[dict[str, Any]]:
    if not isinstance(candles, list):
        raise ValueError("candles must be a list")
    if not candles:
        raise ValueError("candles list is required")
    if len(candles) > MAX_SCAN_CANDLES:
        raise ValueError(f"at most {MAX_SCAN_CANDLES} candles per request")

    prev_ts: datetime | None = None
    for i, c in enumerate(candles):
        if not isinstance(c, dict):
            raise ValueError(f"candle {i} must be an object")
        ts_raw = c.get("ts", c.get("timestamp"))
        if not isinstance(ts_raw, str):
            raise ValueError(f"candle {i} needs an ISO timestamp with an offset")
        try:
            ts = datetime.fromisoformat(ts_raw)
        except ValueError as exc:
            raise ValueError(f"candle {i} timestamp is not ISO 8601") from exc
        if ts.tzinfo is None:
            raise ValueError(f"candle {i} timestamp needs an offset, e.g. +05:30")
        if prev_ts is not None and ts <= prev_ts:
            raise ValueError(f"candle {i} timestamp must be strictly increasing")
        prev_ts = ts

        prices = {f: _positive_decimal(c.get(f), f"candle {i} {f}") for f in _PRICE_FIELDS}
        if not (prices["low"] <= min(prices["open"], prices["close"])
                and prices["high"] >= max(prices["open"], prices["close"])
                and prices["low"] <= prices["high"]):
            raise ValueError(f"candle {i} has inconsistent OHLC values")

        vol_raw = c.get("volume", 0)
        if isinstance(vol_raw, bool) or not isinstance(vol_raw, (int, str)):
            raise ValueError(f"candle {i} volume must be an integer")
        try:
            vol = int(vol_raw)
        except ValueError as exc:
            raise ValueError(f"candle {i} volume must be an integer") from exc
        if vol < 0:
            raise ValueError(f"candle {i} volume cannot be negative")
    return candles
