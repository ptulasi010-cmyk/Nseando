from __future__ import annotations

import re
from decimal import Decimal
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import pandas as pd

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from nse_desk.sector_rotation import NIFTY200_SECTORS, SectorRotationDetector

detector = SectorRotationDetector()
IST = ZoneInfo("Asia/Kolkata")


def _normalise_rotation_frame(raw: Any) -> pd.DataFrame:
    """Convert feed list/dict/DataFrame into sorted, session-scoped OHLCV + indicators.

    Missing indicators are derived only from supplied bars. ATR/relative-volume
    remain NaN until sufficient history exists; the detector then fails closed.
    """
    if raw is None:
        return pd.DataFrame()
    if isinstance(raw, pd.DataFrame):
        frame = raw.copy()
    elif isinstance(raw, dict):
        frame = pd.DataFrame(raw)
    else:
        frame = pd.DataFrame(list(raw))
    if frame.empty:
        return frame

    if "ts" not in frame.columns and "timestamp" in frame.columns:
        frame["ts"] = frame["timestamp"]
    if "ts" not in frame.columns:
        return pd.DataFrame()

    def _parse_ts(value: Any):
        if pd.isna(value):
            return pd.NaT
        # Yahoo chart timestamps are Unix seconds; preserve ISO strings otherwise.
        if isinstance(value, (int, float)):
            return pd.to_datetime(value, unit="s", utc=True).tz_convert(IST)
        stamp = pd.Timestamp(value)
        return stamp.tz_localize(IST) if stamp.tzinfo is None else stamp.tz_convert(IST)

    frame["ts"] = frame["ts"].map(_parse_ts)
    frame = frame.dropna(subset=["ts"]).sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
    required = {"open", "high", "low", "close"}
    if not required.issubset(frame.columns):
        return pd.DataFrame()
    if "volume" not in frame.columns:
        frame["volume"] = 0.0
    for col in required | {"volume"}:
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close", "volume"]).copy()
    frame = frame[(frame["open"] > 0) & (frame["high"] > 0) & (frame["low"] > 0) & (frame["close"] > 0) & (frame["volume"] >= 0)]
    if frame.empty:
        return frame

    frame["session_date"] = frame["ts"].dt.date
    # Position of each bar within its own session. Needed so that relative volume and the
    # overnight true range compare like with like instead of comparing a bar to earlier
    # bars of the same morning.
    frame["bar_index"] = frame.groupby("session_date").cumcount()
    if "vwap" not in frame.columns or frame["vwap"].isna().all():
        if frame["volume"].sum() <= 0:
            return pd.DataFrame()
        typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
        pv = typical * frame["volume"]
        cum_vol = frame.groupby("session_date")["volume"].cumsum().replace(0, float("nan"))
        frame["vwap"] = pv.groupby(frame["session_date"]).cumsum() / cum_vol
    else:
        frame["vwap"] = pd.to_numeric(frame["vwap"], errors="coerce")
        missing_vwap = frame["vwap"].isna()
        if missing_vwap.any():
            typical = (frame["high"] + frame["low"] + frame["close"]) / 3.0
            pv = typical * frame["volume"]
            cum_vol = frame.groupby("session_date")["volume"].cumsum().replace(0, float("nan"))
            calculated = pv.groupby(frame["session_date"]).cumsum() / cum_vol
            frame.loc[missing_vwap, "vwap"] = calculated[missing_vwap]

    prev_bar_close = frame["close"].shift(1)
    session_last_close = frame.groupby("session_date")["close"].last()
    prev_session_close = frame["session_date"].map(session_last_close.shift(1))
    # First bar of a session: the gap from the previous session's close belongs in the true
    # range. Every other bar: the previous bar's close.
    first_bar_mask = frame["bar_index"] == 0
    prev_close = prev_bar_close.copy()
    prev_close.loc[first_bar_mask] = prev_session_close[first_bar_mask]
    true_range = pd.concat([
        frame["high"] - frame["low"],
        (frame["high"] - prev_close).abs(),
        (frame["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    # Wilder ATR over the continuous series, not restarted every session (which left ATR
    # unavailable until 14 bars of the current session had printed).
    calculated_atr = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    if "atr14" in frame.columns:
        frame["atr14"] = pd.to_numeric(frame["atr14"], errors="coerce").fillna(calculated_atr)
    else:
        frame["atr14"] = calculated_atr

    # Relative volume: this bar against the SAME bar of earlier sessions, falling back to
    # earlier bars of this session only when no prior session exists.
    same_bar_baseline = frame.groupby("bar_index")["volume"].transform(
        lambda values: values.shift(1).expanding(min_periods=1).mean()
    )
    intra_session_baseline = frame.groupby("session_date")["volume"].transform(
        lambda values: values.shift(1).expanding(min_periods=1).mean()
    )
    baseline = same_bar_baseline.fillna(intra_session_baseline)
    calculated_rel_vol = frame["volume"] / baseline.where(baseline > 0)
    if "rel_vol" in frame.columns:
        frame["rel_vol"] = pd.to_numeric(frame["rel_vol"], errors="coerce").fillna(calculated_rel_vol)
    else:
        frame["rel_vol"] = calculated_rel_vol
    return frame


def normalise_rotation_inputs(ohlcv_by_symbol: dict[str, Any]) -> dict[str, pd.DataFrame]:
    return {str(symbol).strip().upper(): _normalise_rotation_frame(raw)
            for symbol, raw in (ohlcv_by_symbol or {}).items()}

BULLISH_KEYWORDS = ("rally", "surge", "beat", "order win", "upgrade", "buyback", "guidance hike", "breakout")
BEARISH_KEYWORDS = ("slump", "plunge", "miss", "downgrade", "cut", "crude spike", "brent surge", "investigation")
CRUDE_SPIKE_TERMS = ("brent", "crude spike", "oil surges", "opec cut", "oil jumps")

# Placeholder crude move applied when a headline mentions crude but no measured price move
# was supplied. Prefer passing brent_crude_override from a price feed.
INFERRED_CRUDE_SPIKE_PCT = Decimal("1.80")

# Names a headline may use for a symbol. Matching is on whole words, so a symbol is no
# longer found inside an unrelated word ("ITC" inside "switch", "pitch", "kitchen").
SYMBOL_ALIASES: dict[str, tuple[str, ...]] = {
    "M&M": ("m&m", "mahindra"),
    "BAJAJ-AUTO": ("bajaj auto",),
    "HINDPETRO": ("hind petro", "hindpetro"),
    "ASIANPAINT": ("asian paints",),
    "BERGEPAINT": ("berger paints",),
    "KANSAINER": ("kansai nerolac",),
    "TATAMOTORS": ("tata motors",),
    "HDFCBANK": ("hdfc bank",),
    "ICICIBANK": ("icici bank",),
    "KOTAKBANK": ("kotak bank",),
    "AXISBANK": ("axis bank",),
    "BAJFINANCE": ("bajaj finance",),
    "SUNPHARMA": ("sun pharma",),
    "DRREDDY": ("dr reddy", "dr. reddy"),
    "LTIM": ("ltimindtree", "lti mindtree"),
    "BLUESTARCO": ("blue star",),
    "ANGELONE": ("angel one",),
}


def _symbol_mentioned(symbol: str, text: str) -> bool:
    """Whole-word match of a symbol or one of its aliases against lowercased text."""
    names = {symbol.lower(), *SYMBOL_ALIASES.get(symbol.upper(), ())}
    for name in names:
        pattern = r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])"
        if re.search(pattern, text):
            return True
    return False


def extract_news_catalysts(headlines: list[str]) -> tuple[dict[str, str], Decimal]:
    flags: dict[str, str] = {}
    brent_chg = Decimal("0.0")
    all_symbols = {sym for syms in NIFTY200_SECTORS.values() for sym in syms}

    for h in headlines:
        low = h.lower()
        if any(t in low for t in CRUDE_SPIKE_TERMS):
            brent_chg = INFERRED_CRUDE_SPIKE_PCT
        for sym in all_symbols:
            if not _symbol_mentioned(sym, low):
                continue
            if any(k in low for k in BULLISH_KEYWORDS):
                flags[sym] = "BULLISH_CATALYST"
            elif any(k in low for k in BEARISH_KEYWORDS):
                flags[sym] = "BEARISH_CATALYST"
    return flags, brent_chg


def run_sector_rotation_cycle(
    db: Session,
    ohlcv_by_symbol: dict[str, pd.DataFrame],
    headlines: list[str] | None = None,
    brent_crude_override: Decimal | None = None,
    inr_usd_override: Decimal = Decimal("0.0"),
    order_executor: Any = None,
    sector_detector: Any = None,
) -> dict:
    flags, inferred_brent = extract_news_catalysts(headlines or [])
    brent_chg = brent_crude_override if brent_crude_override is not None else inferred_brent

    active_detector = sector_detector if sector_detector is not None else detector
    normalised_ohlcv = normalise_rotation_inputs(ohlcv_by_symbol)
    signals = active_detector.detect_movements(
        ohlcv_by_symbol=normalised_ohlcv,
        news_flags_by_symbol=flags,
        brent_crude_change_pct=brent_chg,
        usdinr_change_pct=inr_usd_override,
    )

    results = []
    if order_executor is None:
        # Internal order entry: no webhook secret required, because this is not a webhook.
        from nse_desk.desk_main import SignalOrderReq, record_paper_order

        for sig in signals:
            res = record_paper_order(
                SignalOrderReq(
                    secret="",
                    symbol=sig.symbol,
                    sector=sig.sector,
                    product_type="INTRADAY_EQ",
                    side=sig.side,
                    strategy_name=sig.strategy_name,
                    regime="ROTATION",
                    entry_price=Decimal(str(sig.entry_price)),
                    stop_loss=Decimal(str(sig.stop_loss)),
                    target_price=Decimal(str(sig.target_price)),
                    reason=f"[Conf {sig.confidence}] {sig.reason}",
                ),
                db=db,
            )
            results.append({"symbol": sig.symbol, "sector": sig.sector, "side": sig.side, "outcome": res})
    else:
        for sig in signals:
            results.append({"symbol": sig.symbol, "sector": sig.sector, "side": sig.side, "outcome": order_executor(sig)})

    return {
        "status": "OK",
        "signals_detected": len(signals),
        "brent_crude_pct": str(brent_chg),
        "usdinr_change_pct": str(inr_usd_override),
        "symbols_received": len(ohlcv_by_symbol or {}),
        "symbols_normalised": sum(not frame.empty for frame in normalised_ohlcv.values()),
        "catalysts_matched": flags,
        "executions": results,
    }
