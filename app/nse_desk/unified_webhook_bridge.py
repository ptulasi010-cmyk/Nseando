"""Unified webhook payload normalizer bridging Pine Script v5.4 and v6 alerts."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any


def _to_decimal_str(val: Any, default: str | None = None) -> str | None:
    if val is None or val == "":
        return default
    try:
        return str(Decimal(str(val)))
    except (InvalidOperation, ValueError):
        return default


def normalize_tv_webhook_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize TradingView webhook payloads from v5.4 and v6 scanners into one canonical schema."""
    symbol = str(raw.get("symbol") or raw.get("ticker") or "").strip().upper()
    if ":" in symbol:
        symbol = symbol.split(":")[-1]

    side_raw = str(raw.get("side") or raw.get("action") or raw.get("direction") or "").strip().upper()
    if side_raw in {"LONG", "BUY", "BULLISH"}:
        side = "BUY"
    elif side_raw in {"SHORT", "SELL", "BEARISH"}:
        side = "SELL"
    else:
        side = side_raw

    strategy_id = str(raw.get("strategy_id") or raw.get("strategy") or raw.get("setup") or "tv_webhook").strip()
    timeframe = str(raw.get("timeframe") or raw.get("tf") or "5m").strip()
    bar_time = str(
        raw.get("bar_time")
        or raw.get("timestamp")
        or raw.get("time")
        or datetime.now(timezone.utc).isoformat()
    ).strip()

    price = _to_decimal_str(raw.get("price") if raw.get("price") is not None else raw.get("entry"))
    stop_loss = _to_decimal_str(raw.get("stop_loss") if raw.get("stop_loss") is not None else raw.get("sl"))
    target = _to_decimal_str(raw.get("target") if raw.get("target") is not None else raw.get("tp"))
    qty = int(raw.get("qty") or raw.get("quantity") or 0)

    dedupe_key = str(raw.get("alert_id") or f"{symbol}:{strategy_id}:{timeframe}:{bar_time}")

    return {
        "symbol": symbol,
        "side": side,
        "strategy_id": strategy_id,
        "timeframe": timeframe,
        "bar_time": bar_time,
        "price": price,
        "stop_loss": stop_loss,
        "target": target,
        "qty": qty,
        "dedupe_key": dedupe_key,
        "paper_only": True,
    }
