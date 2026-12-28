from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from nse_desk.cost_calculator import (
    EQ_INTRADAY_TXN_RATE,
    NFO_OPTIONS_TXN_RATE,
    apply_slippage_and_round,
    calculate_leg_charges,
    compute_position_qty,
    estimate_charges,
    vix_risk_multiplier,
    vix_slippage_multiplier,
)

Q2 = Decimal("0.01")

# Confirmed via NSE Circular Ref. No. 02/2026 (Download Ref. No. NSE/FATAX/73524, dated March 31, 2026,
# effective April 1, 2026): STT on sale of options in securities is 0.15% (increased from 0.10%).
OPTIONS_SELL_STT_RATE = Decimal("0.0015")
INTRADAY_EQUITY_SELL_STT_RATE = Decimal("0.00025")
DELIVERY_EQUITY_STT_RATE = Decimal("0.0010")


@dataclass(frozen=True, slots=True)
class TcaBreakdown:
    gross_pnl_inr: Decimal
    stt_inr: Decimal
    exchange_txn_inr: Decimal
    sebi_and_stamp_inr: Decimal
    ipft_inr: Decimal
    gst_inr: Decimal
    slippage_inr: Decimal
    total_charges_and_slippage_inr: Decimal
    net_pnl_inr: Decimal


def _r2(val: Decimal) -> Decimal:
    return val.quantize(Q2, rounding=ROUND_HALF_UP)


def compute_nse_tca(
    *,
    segment: Literal["NFO_OPTIONS", "EQUITY_INTRADAY", "EQUITY_DELIVERY"],
    side: Literal["BUY", "SELL"],
    entry_price: Decimal,
    exit_price: Decimal,
    quantity: int,
    slippage_bps: Decimal = Decimal("10.0"),
) -> TcaBreakdown:
    """Unified TCA wrapper delegating statutory leg charges to `nse_desk.cost_calculator`."""
    qty = Decimal(quantity)
    entry_turnover = entry_price * qty
    exit_turnover = exit_price * qty

    if side == "BUY":
        gross_pnl = (exit_price - entry_price) * qty
        buy_val, sell_val = entry_turnover, exit_turnover
    else:
        gross_pnl = (entry_price - exit_price) * qty
        buy_val, sell_val = exit_turnover, entry_turnover

    if segment in ("NFO_OPTIONS", "EQUITY_INTRADAY"):
        calc_seg = "NFO_OPTIONS" if segment == "NFO_OPTIONS" else "EQ_INTRADAY"
        charges = estimate_charges(calc_seg, buy_val, sell_val, num_orders=2)
        stt = charges["stt"]
        exch = charges["txn_charges"]
        sebi_stamp = _r2(charges["sebi_fees"] + charges["stamp_duty"])
        ipft = charges["ipft"]
        gst = charges["gst"]
        statutory_total = _r2(charges["total_charges"] - charges["brokerage"])
    else:
        stt = _r2((entry_turnover + exit_turnover) * DELIVERY_EQUITY_STT_RATE)
        exch = _r2((entry_turnover + exit_turnover) * EQ_INTRADAY_TXN_RATE)
        sebi_stamp = _r2((entry_turnover + exit_turnover) * Decimal("0.000031"))
        ipft = _r2((entry_turnover + exit_turnover) * Decimal("0.000001"))
        gst = _r2((exch + sebi_stamp) * Decimal("0.18"))
        statutory_total = _r2(stt + exch + sebi_stamp + ipft + gst)

    slippage = _r2((entry_turnover + exit_turnover) * (slippage_bps / Decimal("10000")))
    total_drag = _r2(statutory_total + slippage)
    net_pnl = _r2(gross_pnl - total_drag)

    return TcaBreakdown(
        gross_pnl_inr=_r2(gross_pnl),
        stt_inr=stt,
        exchange_txn_inr=exch,
        sebi_and_stamp_inr=sebi_stamp,
        ipft_inr=ipft,
        gst_inr=gst,
        slippage_inr=slippage,
        total_charges_and_slippage_inr=total_drag,
        net_pnl_inr=net_pnl,
    )


__all__ = [
    "DELIVERY_EQUITY_STT_RATE",
    "EQ_INTRADAY_TXN_RATE",
    "INTRADAY_EQUITY_SELL_STT_RATE",
    "NFO_OPTIONS_TXN_RATE",
    "OPTIONS_SELL_STT_RATE",
    "TcaBreakdown",
    "apply_slippage_and_round",
    "calculate_leg_charges",
    "compute_nse_tca",
    "compute_position_qty",
    "estimate_charges",
    "vix_risk_multiplier",
    "vix_slippage_multiplier",
]
