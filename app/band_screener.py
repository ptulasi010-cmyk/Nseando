from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from lifecycle_and_indicators import compute_plus_minus_di_adx
from strategies_registry import MarketBarContext, resolve_authoritative_sector

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN_IST = time(9, 15)


@dataclass(frozen=True, slots=True)
class BandMover:
    symbol: str
    direction: str          # "BULLISH_3_TO_6" or "BEARISH_3_TO_6"
    ref_mode: str           # "prev_close" or "session_open"
    ref_price: Decimal
    current_price: Decimal
    pct_change: Decimal
    bar_volume: int
    session_volume: int
    timestamp: Any


def _to_dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val).strip())
        return d if d.is_finite() else None
    except Exception:
        return None


def _parse_ist(ts: Any) -> datetime | None:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=IST)
    try:
        dt = datetime.fromisoformat(str(ts).strip())
        return dt.astimezone(IST) if dt.tzinfo else dt.replace(tzinfo=IST)
    except Exception:
        return None


def sort_chronological(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(rows) <= 1:
        return rows
    first_dt = _parse_ist(rows[0].get("ts") or rows[0].get("timestamp"))
    last_dt = _parse_ist(rows[-1].get("ts") or rows[-1].get("timestamp"))
    if first_dt and last_dt and first_dt > last_dt:
        return list(reversed(rows))
    return rows


def find_session_open(rows: list[dict[str, Any]], latest_dt: datetime | None) -> Decimal | None:
    if latest_dt is not None:
        target_date = latest_dt.date()
        for row in rows:
            dt = _parse_ist(row.get("ts") or row.get("timestamp"))
            if dt and dt.date() == target_date and dt.time() >= SESSION_OPEN_IST:
                op = _to_dec(row.get("open"))
                if op and op > Decimal("0"):
                    return op
        for row in rows:
            dt = _parse_ist(row.get("ts") or row.get("timestamp"))
            if dt and dt.date() == target_date:
                op = _to_dec(row.get("open"))
                if op and op > Decimal("0"):
                    return op
    return _to_dec(rows[0].get("open"))


def find_prev_close(rows: list[dict[str, Any]], latest_dt: datetime | None) -> Decimal | None:
    if latest_dt is not None:
        target_date = latest_dt.date()
        for row in reversed(rows[:-1]):
            dt = _parse_ist(row.get("ts") or row.get("timestamp"))
            if dt and dt.date() < target_date:
                cl = _to_dec(row.get("close"))
                if cl and cl > Decimal("0"):
                    return cl
    if len(rows) >= 2:
        cl = _to_dec(rows[-2].get("close"))
        if cl and cl > Decimal("0"):
            return cl
    return _to_dec(rows[-1].get("open"))


def compute_session_volume(rows: list[dict[str, Any]], latest_dt: datetime | None) -> int:
    if latest_dt is None:
        return int(_to_dec(rows[-1].get("volume")) or Decimal("0"))
    target_date = latest_dt.date()
    total = 0
    for row in rows:
        dt = _parse_ist(row.get("ts") or row.get("timestamp"))
        if dt and dt.date() == target_date:
            total += int(_to_dec(row.get("volume")) or Decimal("0"))
    return total if total > 0 else int(_to_dec(rows[-1].get("volume")) or Decimal("0"))


def scan_3_to_6_pct_movers(
    candles_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    ref_mode: str = "prev_close",
    min_pct: Decimal = Decimal("3.00"),
    max_pct: Decimal = Decimal("6.00"),
    min_session_volume: int = 0,
    min_rel_vol: Decimal = Decimal("1.20"),
) -> dict[str, list[BandMover]]:
    """
    Scan Nifty 25/200 candle histories for +3%..+6% and -6%..-3% movers.

    Delegates to `screener.BandScreener` (v7.1.7) so the desk has one band rule set. That
    rule additionally requires relative volume >= `min_rel_vol` and the price on the correct
    side of VWAP, which the previous local implementation did not check: a mover on thin
    volume, or a gap up already below VWAP, no longer appears.
    """
    if ref_mode not in ("prev_close", "session_open"):
        raise ValueError("ref_mode must be 'prev_close' or 'session_open'")
    if min_pct < Decimal("0") or max_pct < min_pct:
        raise ValueError(f"Invalid percentage bounds: require 0 <= min_pct <= max_pct")

    from screener.adapters import band_snapshots
    from screener.band_screener import BandScreener, BandType

    snapshots, meta = band_snapshots(candles_by_symbol, min_session_volume=min_session_volume)
    if not snapshots:
        return {"bullish": [], "bearish": []}

    screener = BandScreener(
        min_pct=min_pct, max_pct=max_pct, min_rel_vol=min_rel_vol, basis=ref_mode
    )
    bullish: list[BandMover] = []
    bearish: list[BandMover] = []
    for candidate in screener.scan(snapshots):
        info = meta.get(candidate.symbol, {})
        mover = BandMover(
            symbol=candidate.symbol,
            direction="BULLISH_3_TO_6" if candidate.band_type == BandType.BULL_3_TO_6 else "BEARISH_3_TO_6",
            ref_mode=ref_mode,
            ref_price=(
                candidate.last_price / (Decimal("1") + candidate.pct_change / Decimal("100"))
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            current_price=candidate.last_price,
            pct_change=candidate.pct_change,
            bar_volume=int(info.get("session_volume", 0)),
            session_volume=int(info.get("session_volume", 0)),
            timestamp=info.get("last_ts"),
        )
        (bullish if candidate.band_type == BandType.BULL_3_TO_6 else bearish).append(mover)

    bullish.sort(key=lambda m: m.pct_change, reverse=True)
    bearish.sort(key=lambda m: m.pct_change)
    return {"bullish": bullish, "bearish": bearish}


def _ema(values: list[Decimal], period: int) -> Decimal:
    if not values:
        return Decimal("0")
    if len(values) < period:
        return (sum(values, Decimal("0")) / Decimal(len(values))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    k = Decimal("2") / Decimal(period + 1)
    ema_val = sum(values[:period], Decimal("0")) / Decimal(period)
    for px in values[period:]:
        ema_val = (px * k) + (ema_val * (Decimal("1") - k))
    return ema_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def build_market_bar_context(
    symbol: str,
    raw_rows: list[dict[str, Any]],
    *,
    breadth_adv_dec_ratio: Decimal = Decimal("1.50"),
) -> MarketBarContext:
    """Build a strict-Decimal MarketBarContext from raw OHLCV candles for the 19 strategies."""
    rows = sort_chronological(raw_rows)
    sym = symbol.strip().upper()
    latest = rows[-1]
    latest_dt = _parse_ist(latest.get("ts") or latest.get("timestamp")) or datetime.now(IST)

    closes = [_to_dec(r.get("close")) or Decimal("0") for r in rows]
    highs = [_to_dec(r.get("high")) or Decimal("0") for r in rows]
    lows = [_to_dec(r.get("low")) or Decimal("0") for r in rows]
    vols = [Decimal(str(r.get("volume", 0))) for r in rows]

    ltp = closes[-1]
    prev_close = find_prev_close(rows, latest_dt) or closes[0]
    session_open = find_session_open(rows, latest_dt) or (_to_dec(latest.get("open")) or ltp)

    today_rows = [
        r for r in rows
        if (_parse_ist(r.get("ts") or r.get("timestamp")) or latest_dt).date() == latest_dt.date()
    ] or rows[-6:]

    orb_slice = [
        r for r in today_rows
        if (_parse_ist(r.get("ts") or r.get("timestamp")) or latest_dt).time() < time(9, 30)
    ] or today_rows[:3]
    orb_15m_high = max((_to_dec(r.get("high")) or ltp) for r in orb_slice)
    orb_15m_low = min((_to_dec(r.get("low")) or ltp) for r in orb_slice)

    pv_sum = Decimal("0")
    v_sum = Decimal("0")
    for r in today_rows:
        h = _to_dec(r.get("high")) or ltp
        l = _to_dec(r.get("low")) or ltp
        c = _to_dec(r.get("close")) or ltp
        v = Decimal(str(r.get("volume", 0)))
        if v > Decimal("0"):
            pv_sum += ((h + l + c) / Decimal("3")) * v
            v_sum += v
    vwap = (pv_sum / v_sum).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if v_sum > 0 else ltp

    ema_20 = _ema(closes, 20)
    ema_50 = _ema(closes, 50)
    sma_window = closes[-25:] if len(closes) >= 25 else closes
    sma_25 = (sum(sma_window, Decimal("0")) / Decimal(len(sma_window))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    # 14-period ATR
    tr_list: list[Decimal] = []
    for idx in range(1, len(rows)):
        h = highs[idx]
        l = lows[idx]
        pc = closes[idx - 1]
        tr_list.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr_slice = tr_list[-14:] if tr_list else [max(Decimal("0.05"), highs[-1] - lows[-1])]
    atr_14 = (sum(atr_slice, Decimal("0")) / Decimal(len(atr_slice))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    # 14-period RSI
    gains = Decimal("0")
    losses = Decimal("0")
    start_idx = max(1, len(closes) - 14)
    count = 0
    for idx in range(start_idx, len(closes)):
        diff = closes[idx] - closes[idx - 1]
        if diff > 0:
            gains += diff
        elif diff < 0:
            losses += abs(diff)
        count += 1
    if count == 0 or losses == Decimal("0"):
        rsi_14 = Decimal("70.00") if gains > Decimal("0") else Decimal("50.00")
    else:
        rs = gains / losses
        rsi_14 = (Decimal("100") - (Decimal("100") / (Decimal("1") + rs))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    # RVOL
    hist_vols = vols[:-1][-20:]
    avg_vol = (sum(hist_vols, Decimal("0")) / Decimal(len(hist_vols))) if hist_vols else Decimal("0")
    rvol = (vols[-1] / avg_vol).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if avg_vol > 0 else Decimal("2.00")

    pct_move = abs(((ltp - prev_close) / prev_close) * Decimal("100")) if prev_close > 0 else Decimal("0")
    alpha_score = min(Decimal("99.00"), (Decimal("65.00") + pct_move * Decimal("5.00"))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    di = compute_plus_minus_di_adx(highs, lows, closes, period=14)
    adx_14 = di.adx

    # Inputs for the strategy library (v7.1.6). Bollinger bands are 20-period, 2 sigma.
    ema_9 = _ema(closes, 9)
    # SMA50 and the Bollinger bands degrade over the window that exists, the way `_ema`
    # already does: an early-session bar has 20 candles, not 50, and refusing every library
    # strategy until 13:30 would make the desk useless for the morning. The window used is
    # recorded in the field names only by convention; a 50-period mean over 20 bars is a
    # 20-period mean, and the strategies treat it as "trend context", which it still is.
    sma_50 = (
        sum(closes[-50:], Decimal("0")) / Decimal(len(closes[-50:]))
        if closes
        else Decimal("0")
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    bb_window = closes[-20:]
    if len(bb_window) >= 5:
        bb_mean = sum(bb_window, Decimal("0")) / Decimal(len(bb_window))
        variance = sum(((c - bb_mean) ** 2 for c in bb_window), Decimal("0")) / Decimal(len(bb_window))
        bb_sd = variance.sqrt().quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        bb_upper = (bb_mean + Decimal("2") * bb_sd).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        bb_lower = (bb_mean - Decimal("2") * bb_sd).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        bb_upper = bb_lower = Decimal("0")
    avg_volume_20 = (
        sum(vols[-20:], Decimal("0")) / Decimal(len(vols[-20:])) if vols else Decimal("0")
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return MarketBarContext(
        symbol=sym,
        sector=resolve_authoritative_sector(sym),
        timestamp=latest_dt,
        ltp=ltp,
        open_price=session_open,
        high_price=max(highs),
        low_price=min(lows),
        prev_close=prev_close,
        ema_20=ema_20,
        ema_50=ema_50,
        sma_25=sma_25,
        vwap=vwap,
        orb_15m_high=orb_15m_high,
        orb_15m_low=orb_15m_low,
        adx_14=adx_14,
        plus_di_14=di.plus_di,
        minus_di_14=di.minus_di,
        rsi_14=rsi_14,
        atr_14=atr_14,
        rvol=rvol,
        alpha_score=alpha_score,
        breadth_adv_dec_ratio=breadth_adv_dec_ratio,
        ema_9=ema_9,
        sma_50=sma_50,
        bb_upper=bb_upper,
        bb_lower=bb_lower,
        avg_volume_20=avg_volume_20,
        # No implied-volatility feed exists, so iv_rank stays at the neutral default (50).
        # The two volatility-regime strategies need >= 65 or <= 35 and therefore never fire
        # until an IV source is connected — they fail closed rather than guessing.
    )


def scan_bullish_3_to_6_pct(
    candles_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    ref_mode: str = "prev_close",
    min_pct: Decimal = Decimal("3.00"),
    max_pct: Decimal = Decimal("6.00"),
    min_session_volume: int = 0,
) -> list[BandMover]:
    """Dedicated bullish screener returning stocks moving between +min_pct% and +max_pct%."""
    return scan_3_to_6_pct_movers(
        candles_by_symbol,
        ref_mode=ref_mode,
        min_pct=min_pct,
        max_pct=max_pct,
        min_session_volume=min_session_volume,
    )["bullish"]


def scan_bearish_3_to_6_pct(
    candles_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    ref_mode: str = "prev_close",
    min_pct: Decimal = Decimal("3.00"),
    max_pct: Decimal = Decimal("6.00"),
    min_session_volume: int = 0,
) -> list[BandMover]:
    """Dedicated bearish screener returning stocks moving between -max_pct% and -min_pct%."""
    return scan_3_to_6_pct_movers(
        candles_by_symbol,
        ref_mode=ref_mode,
        min_pct=min_pct,
        max_pct=max_pct,
        min_session_volume=min_session_volume,
    )["bearish"]
