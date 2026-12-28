from __future__ import annotations

import os
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from risk_limits import DAILY_LOSS_LIMIT_PCT, MAX_CONSECUTIVE_LOSSES

IST = ZoneInfo("Asia/Kolkata")

# Canonical NSE trading-holiday calendar. This is the ONLY copy in the codebase;
# nse_desk/stabilizer.py imports it.
#
# 2026: taken from NSE Capital Market circular NSE/CMTR/71775 (12 December 2025) plus
#       addendum NSE/CMTR/72260 (12 January 2026, Municipal Corporation Election,
#       Maharashtra). 16 weekday closures. Weekend-dated occasions are not listed here
#       because the weekday check already closes the market.
NSE_HOLIDAYS_2026: set[date] = {
    date(2026, 1, 15),   # Municipal Corporation Election - Maharashtra (addendum)
    date(2026, 1, 26),   # Republic Day
    date(2026, 3, 3),    # Holi
    date(2026, 3, 26),   # Shri Ram Navami
    date(2026, 3, 31),   # Shri Mahavir Jayanti
    date(2026, 4, 3),    # Good Friday
    date(2026, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
    date(2026, 5, 1),    # Maharashtra Day
    date(2026, 5, 28),   # Bakri Id
    date(2026, 6, 26),   # Muharram
    date(2026, 9, 14),   # Ganesh Chaturthi
    date(2026, 10, 2),   # Mahatma Gandhi Jayanti
    date(2026, 10, 20),  # Dussehra
    date(2026, 11, 10),  # Diwali-Balipratipada
    date(2026, 11, 24),  # Prakash Gurpurb Sri Guru Nanak Dev
    date(2026, 12, 25),  # Christmas
}

# 2027: NSE had NOT published its 2027 trading-holiday circular as of 22 December 2026
# (its holidays page still shows "Holidays for the calendar year 2026"). The lunar and
# government-notified occasions — Holi, Ram Navami, Mahavir Jayanti, Id-Ul-Fitr, Bakri Id,
# Muharram, Ganesh Chaturthi, Dussehra, Diwali, Guru Nanak Jayanti — cannot be derived and
# must not be guessed.
#
# Only the fixed-date holidays that fall on a weekday are listed, as a PROVISIONAL floor.
# This set is used only when ALLOW_PROVISIONAL_CALENDAR=true; the default is to fail
# closed. Replace this block with the published circular and move 2027 into
# CALENDAR_YEARS as soon as NSE issues it.
NSE_HOLIDAYS_2027_PROVISIONAL: set[date] = {
    date(2027, 1, 26),   # Republic Day (Tuesday)
    date(2027, 3, 26),   # Good Friday (Friday; Easter 2027 falls on 28 March)
    date(2027, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti (Wednesday)
}

# Years with a complete, published list. Only these are trusted by default.
CALENDAR_YEARS: frozenset[int] = frozenset({2026})
# Years covered by a provisional floor only, usable with ALLOW_PROVISIONAL_CALENDAR=true.
PROVISIONAL_YEARS: frozenset[int] = frozenset({2027})

# Backwards-compatible alias: this used to be the only copy of the calendar.
NSE_HOLIDAYS = NSE_HOLIDAYS_2026

PROVISIONAL_ENV_VAR = "ALLOW_PROVISIONAL_CALENDAR"


def provisional_allowed() -> bool:
    """True when the operator has opted into trading a provisional calendar year."""
    return os.getenv(PROVISIONAL_ENV_VAR, "").strip().lower() in ("1", "true", "yes", "on")


def holidays_for_year(year: int) -> set[date]:
    """Known holiday dates for a year: the published list, else the provisional floor."""
    if year in CALENDAR_YEARS:
        return set(NSE_HOLIDAYS_2026)
    if year in PROVISIONAL_YEARS:
        return set(NSE_HOLIDAYS_2027_PROVISIONAL)
    return set()


def calendar_covers(check_date: date | None = None) -> bool:
    """True when a published (not provisional) holiday list covers this date's year."""
    d = check_date or datetime.now(IST).date()
    return d.year in CALENDAR_YEARS


def is_trading_holiday(
    check_date: date | None = None,
    extra_holidays: set[date] | None = None,
    allow_provisional: bool | None = None,
) -> bool:
    """Weekend, listed holiday, or a year we cannot verify — all count as non-trading.

    Fails CLOSED: a year with no published list returns True (closed) rather than False,
    so a stale calendar stops the desk instead of trading through every holiday. An
    operator may opt into the provisional floor with ALLOW_PROVISIONAL_CALENDAR=true,
    which still misses the festival dates NSE has not announced yet.
    """
    d = check_date or datetime.now(IST).date()
    if d.weekday() >= 5:
        return True

    allowed = provisional_allowed() if allow_provisional is None else allow_provisional
    if d.year in CALENDAR_YEARS:
        return d in (NSE_HOLIDAYS_2026 | (extra_holidays or set()))
    if d.year in PROVISIONAL_YEARS and allowed:
        return d in (NSE_HOLIDAYS_2027_PROVISIONAL | (extra_holidays or set()))
    return True


def calendar_status(check_date: date | None = None) -> str:
    d = check_date or datetime.now(IST).date()
    if d.year in CALENDAR_YEARS:
        return f"OK (published NSE list covers {d.year}, {len(NSE_HOLIDAYS_2026)} weekday closures)"
    if d.year in PROVISIONAL_YEARS:
        if provisional_allowed():
            return (
                f"PROVISIONAL_CALENDAR ({d.year}): NSE has not published the {d.year} list. "
                f"Only {len(NSE_HOLIDAYS_2027_PROVISIONAL)} fixed-date holidays are known; the "
                f"festival dates (Holi, Id, Diwali, Dussehra, ...) are missing and the desk may "
                f"trade on them. Add the published circular to nse_desk/guards.py."
            )
        return (
            f"PROVISIONAL_CALENDAR_BLOCKED ({d.year}): NSE has not published the {d.year} list, so "
            f"trading is blocked. Add the circular to nse_desk/guards.py, or set "
            f"{PROVISIONAL_ENV_VAR}=true to trade on the fixed-date floor only."
        )
    return (
        f"CALENDAR_NOT_COVERED: no holiday list for {d.year}. "
        f"Covered years: {sorted(CALENDAR_YEARS)}. Trading is blocked until the list is added."
    )


def check_latency_guard(
    event_ts: datetime,
    now_ts: datetime | None = None,
    max_lag_seconds: float = 5.0,
) -> tuple[bool, str]:
    now = now_ts or datetime.now(IST)
    if event_ts.tzinfo is None:
        event_ts = event_ts.replace(tzinfo=IST)
    lag = (now - event_ts).total_seconds()
    if lag > max_lag_seconds:
        return False, f"STALE_EVENT (lag={lag:.2f}s > {max_lag_seconds}s)"
    return True, "OK"


def check_risk_circuit_breakers(
    *,
    day_start_equity: Decimal,
    current_equity: Decimal,
    consecutive_sl_count: int,
    max_daily_drawdown_pct: Decimal | None = None,
    max_consecutive_sl: int | None = None,
) -> tuple[bool, str]:
    """Daily loss and losing-streak breakers. Limits come from risk_limits."""
    limit = DAILY_LOSS_LIMIT_PCT if max_daily_drawdown_pct is None else max_daily_drawdown_pct
    streak_limit = MAX_CONSECUTIVE_LOSSES if max_consecutive_sl is None else max_consecutive_sl
    if day_start_equity > Decimal("0"):
        dd_pct = (day_start_equity - current_equity) / day_start_equity * Decimal("100")
        if dd_pct >= limit:
            return False, f"DAILY_DRAWDOWN_KILL_SWITCH (dd={dd_pct:.2f}% >= {limit}%)"

    if consecutive_sl_count >= streak_limit:
        return False, f"CONSECUTIVE_SL_HALT ({consecutive_sl_count} >= {streak_limit}, session only)"

    return True, "OK"
