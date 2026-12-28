"""Single source of truth for every risk limit in Node709.

Before v7.1.1 the same limit existed three times with three different values
(2%, 2% and 3% for the daily loss cap; three different treatments of a losing
streak). Every module now imports from here, so a change is made once.

These are engineering defaults, not validated risk parameters. They are set
conservatively; an operator may override them, but only here.
"""
from __future__ import annotations

from decimal import Decimal

# --- capital and per-trade sizing -------------------------------------------------
CAPITAL_INR = Decimal("10000000.00")
BASE_RISK_PCT = Decimal("0.01")                      # 1% of equity per trade
MAX_SINGLE_TRADE_NOTIONAL_PCT = Decimal("0.15")      # 15% of equity in one position
MAX_SECTOR_NOTIONAL_PCT = Decimal("0.25")            # 25% of equity in one sector
MAX_GROSS_EXPOSURE_PCT = Decimal("1.00")             # 100% of equity gross, no leverage
MIN_STOP_DISTANCE_PCT = Decimal("0.20")              # reject stops tighter than 0.20% of price

# --- daily and portfolio loss limits ----------------------------------------------
DAILY_LOSS_LIMIT_PCT = Decimal("2.00")               # halt for the session at -2% realized
RISK_THROTTLE_DRAWDOWN_PCT = Decimal("1.00")         # halve risk after a -1% session
MAX_CONSECUTIVE_LOSSES = 3                           # halt for the session at 3 losses in a row
MAX_PEAK_DRAWDOWN_PCT = Decimal("8.00")              # halt until manually reset at -8% from peak

# --- de-risking schedule as drawdown deepens --------------------------------------
DRAWDOWN_RISK_STEPS: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("10.00"), Decimal("0.25")),             # >= 10% down -> quarter risk
    (Decimal("5.00"), Decimal("0.50")),              # >= 5% down  -> half risk
    (Decimal("0.00"), Decimal("1.00")),
)

# --- strategy health gate ----------------------------------------------------------
STRATEGY_PAUSE_WINDOW = 10                           # completed trades examined
STRATEGY_PAUSE_MIN_WIN_RATE = Decimal("0.25")        # below this -> shadow mode
STRATEGY_PAUSE_SHADOW_TRADES = 20                    # shadow for N trades, then re-test
