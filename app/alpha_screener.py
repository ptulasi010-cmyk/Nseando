from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
EARLIEST_OVERRIDE_TIME = time(9, 30)


@dataclass(frozen=True, slots=True)
class BlockDealDecision:
    symbol: str
    allow_trade: bool
    direction: str
    entry_price: Decimal
    stop_price: Decimal
    reason: str


def evaluate_clean_block_absorption(
    *,
    symbol: str,
    timestamp: datetime,
    block_price: Decimal,
    stake_cleared_cleanly: bool,
    ltp: Decimal,
    orb_15m_high: Decimal,
    vwap: Decimal,
    rvol: Decimal,
) -> BlockDealDecision:
    sym = symbol.upper()
    ts_ist = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
    if ts_ist.time() < EARLIEST_OVERRIDE_TIME:
        return BlockDealDecision(
            symbol=sym,
            allow_trade=False,
            direction="NONE",
            entry_price=ltp,
            stop_price=block_price,
            reason="BLOCKED_BEFORE_0930_IST",
        )
    if not stake_cleared_cleanly:
        return BlockDealDecision(
            symbol=sym,
            allow_trade=False,
            direction="NONE",
            entry_price=ltp,
            stop_price=block_price,
            reason="EVENT_RISK_BLOCK_UNCLEARED_SUPPLY",
        )
    if ltp <= block_price or ltp <= orb_15m_high or ltp <= vwap or rvol < Decimal("2.0"):
        return BlockDealDecision(
            symbol=sym,
            allow_trade=False,
            direction="NONE",
            entry_price=ltp,
            stop_price=block_price,
            reason="AWAIT_ORB_VWAP_AND_RVOL_CONFIRMATION",
        )

    stop_px = max(block_price, vwap).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if stop_px >= ltp:
        stop_px = (ltp * Decimal("0.985")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return BlockDealDecision(
        symbol=sym,
        allow_trade=True,
        direction="BUY",
        entry_price=ltp.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        stop_price=stop_px,
        reason="CLEAN_BLOCK_ABSORPTION_RECLAIM",
    )
