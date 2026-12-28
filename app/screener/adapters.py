"""Turn the desk's candle dictionaries into the screener package's snapshots.

The package works on snapshots (one flat record per symbol) while the desk holds candle
history. Building the snapshot from `band_screener.build_market_bar_context` means the
screeners see exactly the numbers the strategies and the backtester see — one indicator
definition for the whole system.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable

from screener.alpha_screener import AlphaSnapshot
from screener.band_screener import BandSnapshot


def _contexts(candles_by_symbol: dict[str, list[dict[str, Any]]]):
    """Yield (symbol, context, session_volume, last_ts) for every usable symbol."""
    from band_screener import (
        build_market_bar_context,
        compute_session_volume,
        _parse_ist,
        sort_chronological,
    )

    for raw_symbol, raw_rows in (candles_by_symbol or {}).items():
        if not raw_rows:
            continue
        rows = sort_chronological(raw_rows)
        latest = rows[-1]
        latest_dt = _parse_ist(latest.get("ts") or latest.get("timestamp"))
        try:
            ctx = build_market_bar_context(raw_symbol, rows)
        except Exception:
            # One malformed symbol must not take the whole screen down.
            continue
        if ctx.ltp <= Decimal("0") or ctx.avg_volume_20 <= Decimal("0"):
            continue
        session_volume = compute_session_volume(rows, latest_dt)
        yield raw_symbol.strip().upper(), ctx, session_volume, latest.get("ts") or latest.get("timestamp")


def band_snapshots(
    candles_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    min_session_volume: int = 0,
) -> tuple[list[BandSnapshot], dict[str, dict[str, Any]]]:
    """Band snapshots plus the context each one came from, keyed by symbol."""
    snapshots: list[BandSnapshot] = []
    meta: dict[str, dict[str, Any]] = {}
    for symbol, ctx, session_volume, last_ts in _contexts(candles_by_symbol):
        if session_volume < min_session_volume:
            continue
        snapshots.append(
            BandSnapshot(
                symbol=symbol,
                prev_close=ctx.prev_close,
                session_open=ctx.open_price,
                last_price=ctx.ltp,
                # The package divides `volume` by `avg_volume_20`, so both must be the same
                # kind of quantity: the LAST BAR against the per-bar average, which is what
                # rvol means. Feeding the cumulative session volume here inflated relative
                # volume roughly 24x (one session is ~24 five-minute bars).
                volume=ctx.rvol * ctx.avg_volume_20 if ctx.rvol > Decimal("0") else ctx.avg_volume_20,
                avg_volume_20=ctx.avg_volume_20,
                vwap=ctx.vwap,
            )
        )
        meta[symbol] = {
            "session_volume": session_volume,
            "last_ts": last_ts,
            "rvol": ctx.rvol,
        }
    return snapshots, meta


def alpha_snapshots(
    candles_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    benchmark_pct_change: Decimal = Decimal("0.0"),
    min_session_volume: int = 0,
) -> list[AlphaSnapshot]:
    """Alpha snapshots: every symbol measured against the same benchmark move."""
    out: list[AlphaSnapshot] = []
    for symbol, ctx, session_volume, _ts in _contexts(candles_by_symbol):
        if session_volume < min_session_volume:
            continue
        out.append(
            AlphaSnapshot(
                symbol=symbol,
                close=ctx.ltp,
                prev_close=ctx.prev_close,
                vwap=ctx.vwap,
                # Same units as avg_volume_20: the last bar, not the session total.
                volume=ctx.rvol * ctx.avg_volume_20 if ctx.rvol > Decimal("0") else ctx.avg_volume_20,
                avg_volume_20=ctx.avg_volume_20,
                atr_14=ctx.atr_14,
                adx_14=ctx.adx_14,
                benchmark_pct_change=benchmark_pct_change,
            )
        )
    return out


def news_items(headlines: Iterable[Any], symbol_of=None):
    """Wrap raw headlines as the package's NewsItem.

    Accepts plain strings (attributed to `symbol_of`, default "MARKET") or objects that
    already carry a symbol and a headline/title.
    """
    from screener.news_screener import NewsItem

    items = []
    for raw in headlines or []:
        if isinstance(raw, str):
            items.append(NewsItem(symbol=symbol_of(raw) if symbol_of else "MARKET", headline=raw))
            continue
        symbol = getattr(raw, "symbol", None) or "MARKET"
        headline = getattr(raw, "headline", None) or getattr(raw, "title", "") or str(raw)
        items.append(NewsItem(symbol=str(symbol), headline=str(headline)))
    return items
