"""
Interval candle builder for live ticks.

* Candles are anchored to the NSE session open (09:15 IST) and close at each interval boundary.
* Bar volume is the increase in cumulative day volume between candles. Feeds send cumulative
  volume, so the value is never the day total. Volume before the first observed tick is unknown
  and excluded from the first candle.
* Ticks outside 09:15-15:30 IST, out-of-order ticks, and cumulative-volume regressions are rejected
  and counted, not silently merged.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)
SESSION_MINUTES = 375  # 09:15 to 15:30
VALID_INTERVALS = (1, 3, 5, 15, 30, 60)

ACCEPTED = "ACCEPTED"
OUTSIDE_SESSION = "OUTSIDE_SESSION"
OUT_OF_ORDER = "OUT_OF_ORDER"


@dataclass(slots=True)
class OpenCandle:
    symbol: str
    token: str
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    tick_count: int
    last_cum_volume: int
    base_cum_volume: int
    last_ts: datetime

    @property
    def volume(self) -> int:
        return max(0, self.last_cum_volume - self.base_cum_volume)


@dataclass(frozen=True, slots=True)
class ClosedCandle:
    symbol: str
    token: str
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    tick_count: int


@dataclass
class CandleBuilder:
    interval_minutes: int = 1
    _open: dict[str, OpenCandle] = field(default_factory=dict)
    _closed: dict[str, list[ClosedCandle]] = field(default_factory=dict)
    rejected: dict[str, int] = field(default_factory=lambda: {OUTSIDE_SESSION: 0, OUT_OF_ORDER: 0, "VOLUME_REGRESSION": 0})

    def __post_init__(self) -> None:
        if self.interval_minutes not in VALID_INTERVALS:
            raise ValueError(f"interval_minutes must be one of {VALID_INTERVALS}")

    def bucket_start(self, ts: datetime) -> datetime | None:
        t = ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=IST)
        if t.time() < SESSION_OPEN or t.time() >= SESSION_CLOSE:
            return None
        open_dt = datetime.combine(t.date(), SESSION_OPEN, tzinfo=IST)
        minutes = int((t - open_dt).total_seconds() // 60)
        return open_dt + timedelta(minutes=(minutes // self.interval_minutes) * self.interval_minutes)

    def _finalize(self, c: OpenCandle) -> None:
        self._closed.setdefault(c.symbol, []).append(
            ClosedCandle(
                symbol=c.symbol, token=c.token, start=c.start, open=c.open, high=c.high, low=c.low,
                close=c.close, volume=c.volume, tick_count=c.tick_count,
            )
        )

    def add_tick(self, *, symbol: str, token: str, ltp: Decimal, cumulative_volume: int, ts: datetime) -> str:
        sym = symbol.strip().upper()
        ts_ist = ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=IST)
        start = self.bucket_start(ts_ist)
        if start is None:
            self.rejected[OUTSIDE_SESSION] += 1
            return OUTSIDE_SESSION

        cur = self._open.get(sym)
        if cur is not None and start < cur.start:
            self.rejected[OUT_OF_ORDER] += 1
            return OUT_OF_ORDER

        if cur is None or start > cur.start:
            base = cur.last_cum_volume if cur is not None else cumulative_volume
            if cur is not None:
                self._finalize(cur)
            self._open[sym] = OpenCandle(
                symbol=sym, token=str(token), start=start, open=ltp, high=ltp, low=ltp, close=ltp,
                tick_count=1, last_cum_volume=max(cumulative_volume, base), base_cum_volume=base, last_ts=ts_ist,
            )
            return ACCEPTED

        cum = cumulative_volume
        if cum < cur.last_cum_volume:
            self.rejected["VOLUME_REGRESSION"] += 1
            cum = cur.last_cum_volume
        cur.high = max(cur.high, ltp)
        cur.low = min(cur.low, ltp)
        cur.close = ltp
        cur.tick_count += 1
        cur.last_cum_volume = cum
        cur.last_ts = ts_ist
        return ACCEPTED

    def current(self, symbol: str) -> OpenCandle | None:
        return self._open.get(symbol.strip().upper())

    def closed(self, symbol: str) -> list[ClosedCandle]:
        return list(self._closed.get(symbol.strip().upper(), []))

    def end_session(self, symbol: str) -> ClosedCandle | None:
        """Close the in-progress candle at session end so it is not lost."""
        sym = symbol.strip().upper()
        cur = self._open.pop(sym, None)
        if cur is None:
            return None
        self._finalize(cur)
        return self._closed[sym][-1]
