"""
Paper execution rules for stop, target, gap and quantity handling.

Conventions
-----------
* BUY positions: stop is below entry, target is above.  SELL positions: mirrored.
* Gaps: if the bar opens through the stop, the fill is the open (worse than the stop).
  If the bar opens through the target, the fill is the open.
* Same-bar conflict: when a single intrabar range touches both stop and target, the stop is
  assumed to fill first. This is the conservative choice; the bar's path is not known.
* Quantities are rounded DOWN to the lot size, never up.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Literal

Side = Literal["BUY", "SELL"]


@dataclass(frozen=True, slots=True)
class BarExit:
    triggered: bool
    reason: str | None  # "STOP_LOSS" | "TARGET_HIT" | None
    fill_price: Decimal | None
    gap_through: bool
    conflict_resolved_to_stop: bool


_NO_EXIT = BarExit(False, None, None, False, False)


def _validate_prices(*values: Decimal) -> None:
    for v in values:
        if v <= Decimal("0"):
            raise ValueError("prices must be positive")


def evaluate_bar_exit(
    *,
    side: Side,
    stop_price: Decimal,
    target_price: Decimal,
    bar_open: Decimal,
    bar_high: Decimal,
    bar_low: Decimal,
) -> BarExit:
    _validate_prices(stop_price, target_price, bar_open, bar_high, bar_low)
    if bar_low > bar_high or not (bar_low <= bar_open <= bar_high):
        raise ValueError("inconsistent OHLC bar")

    if side == "BUY":
        if stop_price >= target_price:
            raise ValueError("long position needs stop below target")
        if bar_open <= stop_price:
            return BarExit(True, "STOP_LOSS", bar_open, True, False)
        if bar_open >= target_price:
            return BarExit(True, "TARGET_HIT", bar_open, True, False)
        stop_hit = bar_low <= stop_price
        target_hit = bar_high >= target_price
        if stop_hit and target_hit:
            return BarExit(True, "STOP_LOSS", stop_price, False, True)
        if stop_hit:
            return BarExit(True, "STOP_LOSS", stop_price, False, False)
        if target_hit:
            return BarExit(True, "TARGET_HIT", target_price, False, False)
        return _NO_EXIT

    if side == "SELL":
        if stop_price <= target_price:
            raise ValueError("short position needs stop above target")
        if bar_open >= stop_price:
            return BarExit(True, "STOP_LOSS", bar_open, True, False)
        if bar_open <= target_price:
            return BarExit(True, "TARGET_HIT", bar_open, True, False)
        stop_hit = bar_high >= stop_price
        target_hit = bar_low <= target_price
        if stop_hit and target_hit:
            return BarExit(True, "STOP_LOSS", stop_price, False, True)
        if stop_hit:
            return BarExit(True, "STOP_LOSS", stop_price, False, False)
        if target_hit:
            return BarExit(True, "TARGET_HIT", target_price, False, False)
        return _NO_EXIT

    raise ValueError(f"unknown side: {side}")


def round_down_to_lot(quantity: int, lot_size: int) -> int:
    """Largest multiple of lot_size not exceeding quantity. Never rounds up."""
    if lot_size <= 0:
        raise ValueError("lot_size must be positive")
    if quantity <= 0:
        return 0
    lots = (Decimal(quantity) / Decimal(lot_size)).to_integral_value(rounding=ROUND_DOWN)
    return int(lots) * lot_size


def simulate_partial_fill(*, requested_qty: int, available_qty: int, lot_size: int = 1) -> int:
    """Fill the smaller of the request and available liquidity, rounded down to whole lots."""
    if requested_qty <= 0 or available_qty <= 0:
        return 0
    return round_down_to_lot(min(requested_qty, available_qty), lot_size)
