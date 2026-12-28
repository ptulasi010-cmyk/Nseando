from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from nse_desk.cost_calculator import calculate_leg_charges
from nse_desk.guards import NSE_HOLIDAYS, holidays_for_year
from risk_limits import DAILY_LOSS_LIMIT_PCT, MAX_CONSECUTIVE_LOSSES, RISK_THROTTLE_DRAWDOWN_PCT

# Single canonical calendar lives in nse_desk/guards.py; re-exported for old callers.
NSE_HOLIDAYS_2026 = NSE_HOLIDAYS

# Single canonical lot-size table. Index lots as published after the November 2024
# revision; stock lots as per the F&O contract master. strategy_trade_plan imports
# this table rather than keeping a second copy.
NSE_LOT_SIZES: dict[str, int] = {
    "NIFTY": 75, "BANKNIFTY": 30, "FINNIFTY": 65, "MIDCPNIFTY": 120,
    "TITAN": 175, "JSWSTEEL": 675, "HCLTECH": 350, "TCS": 175,
    "WIPRO": 3000, "INFY": 400, "BSE": 375, "RELIANCE": 500,
    "HDFCBANK": 550, "SBIN": 750,
}


def resolve_lot_size(symbol: str) -> int | None:
    """Lot size for an underlying, or None when it is not in the table.

    Returns None rather than a made-up default: an unknown contract must be rejected,
    not traded at a guessed size. Add the symbol here from the exchange contract master.
    """
    return NSE_LOT_SIZES.get(str(symbol).strip().upper())


def dec(val: float | str | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calc_nse_charges_decimal(product_type: str, side: str, qty: int, price: Decimal) -> Decimal:
    """Statutory charges for ONE leg, in rupees.

    Delegates to nse_desk.cost_calculator so there is a single charge model. The previous
    local copy applied 0.0625% STT to option sales, a rate that was replaced in October
    2024 (0.10%) and again on 1 April 2026 (0.15%, Finance Act 2026).
    """
    turnover = dec(Decimal(qty) * price)
    if turnover <= Decimal("0.00") or qty <= 0:
        return Decimal("0.00")
    if product_type == "INTRADAY_EQ":
        segment, num_orders = "EQ_INTRADAY", 1
    elif product_type == "DELIVERY_EQ":
        segment, num_orders = "EQ_DELIVERY", 1
    else:
        segment = "NFO_OPTIONS"
        num_orders = 2 if "SPREAD" in product_type else 1
    return calculate_leg_charges(segment, side, turnover, num_orders)["total_charges"]


def get_nse_monthly_expiry(year: int, month: int, today: date | None = None) -> date:
    """Last Tuesday of the month, rolled back over weekends and holidays.

    When `today` is supplied and the computed expiry is already in the past, roll forward
    to the next month's expiry. Without that roll the desk built contracts against a series
    that no longer traded.
    """
    def _expiry_for(y: int, m: int) -> date:
        last_day = date(y, m, monthrange(y, m)[1])
        offset = (last_day.weekday() - 1) % 7  # Last Tuesday
        expiry = last_day - timedelta(days=offset)
        known_holidays = holidays_for_year(expiry.year)
        while expiry.weekday() >= 5 or expiry in known_holidays:
            expiry -= timedelta(days=1)
            known_holidays = holidays_for_year(expiry.year)
        return expiry

    expiry = _expiry_for(year, month)
    if today is not None:
        guard = 0
        while expiry < today and guard < 24:
            month += 1
            if month > 12:
                month, year = 1, year + 1
            expiry = _expiry_for(year, month)
            guard += 1
    return expiry


def is_physical_delivery_cutoff(today: date, contract_expiry: date, is_index: bool = False) -> bool:
    if is_index:
        return False
    trading_days = 0
    cur = today
    while cur < contract_expiry:
        cur += timedelta(days=1)
        if cur.weekday() < 5 and cur not in holidays_for_year(cur.year):
            trading_days += 1
    return trading_days <= 2


@dataclass
class PortfolioGuardState:
    halted: bool
    reason: str
    active_risk_pct: Decimal
    day_pnl: Decimal
    mtm_floor: Decimal | None


class PortfolioStabilizer:
    def __init__(
        self,
        initial_capital: Decimal,
        base_risk_pct: Decimal,
        max_per_sector: int = 2,
        max_per_underlying: int = 1,
    ) -> None:
        self.initial_capital = initial_capital
        self.base_risk_pct = base_risk_pct
        self.max_per_sector = max_per_sector
        self.max_per_underlying = max_per_underlying
        self.mtm_peak = Decimal("0.00")
        self.mtm_floor: Decimal | None = None
        # Session the peak belongs to. A profit lock is a within-day device: carrying the
        # peak across sessions halted the desk at the open of every day after a good one.
        self.session_date: date | None = None

    def reset_session(self, session_date: date | None = None) -> None:
        """Start a new session: clear the intraday peak and its protected floor."""
        self.session_date = session_date
        self.mtm_peak = Decimal("0.00")
        self.mtm_floor = None

    def _roll_session_if_needed(self, session_date: date | None) -> None:
        if session_date is not None and session_date != self.session_date:
            self.reset_session(session_date)

    def evaluate(
        self,
        day_pnl: Decimal,
        consecutive_losses: int,
        india_vix: Decimal | None = None,
        session_date: date | None = None,
        commit: bool = True,
    ) -> PortfolioGuardState:
        """Assess the desk guard.

        `session_date` scopes the profit lock to one session. `commit=False` answers the same
        question without updating any state, for read-only callers such as the dashboard.
        """
        self._roll_session_if_needed(session_date)
        peak = self.mtm_peak
        floor = self.mtm_floor
        if commit:
            if day_pnl > peak:
                peak = day_pnl
            if peak >= dec(self.initial_capital * Decimal("0.015")):
                floor = dec(peak * Decimal("0.50"))
            self.mtm_peak = peak
            self.mtm_floor = floor

        kill_loss = -dec(self.initial_capital * (DAILY_LOSS_LIMIT_PCT / Decimal("100")))
        if day_pnl <= kill_loss:
            return PortfolioGuardState(
                True,
                f"DAILY_KILLSWITCH (-{DAILY_LOSS_LIMIT_PCT}% breached: Rs {day_pnl})",
                Decimal("0.00"),
                day_pnl,
                floor,
            )

        if floor is not None and day_pnl <= floor:
            return PortfolioGuardState(
                True, f"MTM_PROFIT_LOCK (Protected floor Rs {floor})", Decimal("0.00"), day_pnl, floor
            )

        throttle_loss = -dec(self.initial_capital * (RISK_THROTTLE_DRAWDOWN_PCT / Decimal("100")))
        base_after_dd = (
            dec(self.base_risk_pct / Decimal("2"))
            if (day_pnl <= throttle_loss or consecutive_losses >= MAX_CONSECUTIVE_LOSSES)
            else self.base_risk_pct
        )
        risk_pct = dec(base_after_dd * vix_risk_multiplier(india_vix))
        return PortfolioGuardState(False, "ACTIVE", risk_pct, day_pnl, floor)

    def state(
        self,
        day_pnl: Decimal,
        consecutive_losses: int,
        india_vix: Decimal | None = None,
        session_date: date | None = None,
    ) -> PortfolioGuardState:
        """Read-only view of evaluate(); safe to call from a GET handler."""
        return self.evaluate(day_pnl, consecutive_losses, india_vix, session_date, commit=False)

    def check_concentration(self, base_symbol: str, sector: str, open_positions: list[dict]) -> tuple[bool, str]:
        if sum(1 for p in open_positions if p["base_symbol"] == base_symbol) >= self.max_per_underlying:
            return False, f"CONCENTRATION_BLOCK: Already holding {base_symbol}"
        if sum(1 for p in open_positions if p["sector"] == sector) >= self.max_per_sector:
            return False, f"SECTOR_CAP_BLOCK: {sector} reached {self.max_per_sector} active trades"
        return True, "OK"


def vix_risk_multiplier(india_vix: Decimal | None) -> Decimal:
    """Scales risk budget down when India VIX rises above calm thresholds."""
    if india_vix is None or india_vix <= Decimal("15.0"):
        return Decimal("1.00")
    if india_vix <= Decimal("20.0"):
        return Decimal("0.75")
    if india_vix <= Decimal("25.0"):
        return Decimal("0.50")
    return Decimal("0.25")


def vix_slippage_multiplier(india_vix: Decimal | None) -> Decimal:
    """Widens modeled slippage during turbulent India VIX regimes."""
    if india_vix is None or india_vix <= Decimal("15.0"):
        return Decimal("1.00")
    if india_vix <= Decimal("20.0"):
        return Decimal("1.25")
    if india_vix <= Decimal("25.0"):
        return Decimal("1.50")
    return Decimal("2.00")


class FeedHeartbeatGuard:
    """Circuit breaker that halts new executions if tick/data feed heartbeats go stale."""

    def __init__(self, max_stale_seconds: float = 5.0) -> None:
        self.max_stale_seconds = max_stale_seconds
        self.last_heartbeat: datetime | None = None

    def beat(self, now: datetime) -> None:
        self.last_heartbeat = now

    def is_healthy(self, now: datetime) -> tuple[bool, str]:
        if self.last_heartbeat is None:
            return False, "FEED_HEARTBEAT_MISSING"
        age = (now - self.last_heartbeat).total_seconds()
        if age > self.max_stale_seconds:
            return False, f"FEED_HEARTBEAT_STALE ({age:.2f}s > {self.max_stale_seconds:.2f}s)"
        return True, f"OK ({age:.2f}s)"
