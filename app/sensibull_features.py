"""
Sensibull-style analysis on top of the existing option chain and strategy builder.

Every output is an analysis of the inputs given. Model outputs are labelled as models.
Nothing here places orders.
  * probability_of_profit: risk-neutral lognormal model on implied volatility. An estimate, not a forecast.
  * oi_profile / iv_profile: read a real chain snapshot. They never fabricate chain data.
  * payoff_table: expiry P&L at spot moves, net of charges.
"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Sequence

from options_strategy_builder import (
    INDEX_STRIKE_STEPS,
    OptionChainRow,
    OptionLegSpec,
    compute_chain_analytics,
)

POP_GRID_POINTS = 3201
POP_Z_RANGE = 8.0


def expiry_pnl_inr(legs: Sequence[OptionLegSpec], spot_at_expiry: Decimal, lot_size: int, total_charges: Decimal) -> Decimal:
    """Net P&L at expiry for the position, after charges. Same rule as analyze_multi_leg_strategy."""
    pnl = Decimal("0")
    for leg in legs:
        qty = Decimal(leg.lots * lot_size)
        if leg.option_type == "CE":
            intrinsic = max(Decimal("0"), spot_at_expiry - leg.strike)
        else:
            intrinsic = max(Decimal("0"), leg.strike - spot_at_expiry)
        pnl += (intrinsic - leg.premium) * qty if leg.action == "BUY" else (leg.premium - intrinsic) * qty
    return (pnl - total_charges).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _norm_pdf(z: float) -> float:
    return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


def probability_of_profit(
    *,
    legs: Sequence[OptionLegSpec],
    spot: Decimal,
    days_to_expiry: Decimal,
    lot_size: int,
    total_charges: Decimal,
    risk_free_rate: float = 0.065,
) -> dict[str, object]:
    """
    Share of the risk-neutral price distribution at expiry where the position makes money after charges.
    Assumes a lognormal price with zero drift under the risk-neutral measure, volatility equal to the
    average leg IV, and no smile or jump effects. It is a model estimate, not a forecast.
    """
    if not legs:
        raise ValueError("at least one leg is required")
    iv_avg = sum(float(l.iv_pct) for l in legs) / len(legs)
    if float(days_to_expiry) <= 0:
        at_spot = expiry_pnl_inr(legs, spot, lot_size, total_charges) > 0
        return {"pop": 1.0 if at_spot else 0.0, "method": "EXPIRY_NOW_DETERMINISTIC",
                "iv_pct_used": round(iv_avg, 2), "note": "zero days to expiry: outcome at the current spot"}

    t = float(days_to_expiry) / 365.0
    sigma = max(iv_avg / 100.0, 1e-4)
    sd = sigma * math.sqrt(t)
    mean_log = math.log(float(spot)) + (risk_free_rate - 0.5 * sigma * sigma) * t

    step = 2.0 * POP_Z_RANGE / (POP_GRID_POINTS - 1)
    total_w = 0.0
    win_w = 0.0
    for i in range(POP_GRID_POINTS):
        z = -POP_Z_RANGE + i * step
        w = _norm_pdf(z) * step
        s_t = math.exp(mean_log + sd * z)
        pnl = expiry_pnl_inr(legs, Decimal(repr(round(s_t, 4))), lot_size, total_charges)
        total_w += w
        if pnl > 0:
            win_w += w
    pop = win_w / total_w if total_w > 0 else 0.0
    return {
        "pop": round(pop, 4),
        "method": "LOGNORMAL_RISK_NEUTRAL_ZERO_DRIFT",
        "iv_pct_used": round(iv_avg, 2),
        "days_to_expiry": str(days_to_expiry),
        "note": "model estimate from implied volatility; not a forecast of price",
    }


def payoff_table(
    *,
    legs: Sequence[OptionLegSpec],
    spot: Decimal,
    lot_size: int,
    total_charges: Decimal,
    moves_pct: Iterable[int] = range(-5, 6),
) -> list[dict[str, str]]:
    rows = []
    for m in moves_pct:
        s = (spot * (Decimal(1) + Decimal(m) / Decimal(100))).quantize(Decimal("0.05"), rounding=ROUND_HALF_UP)
        rows.append({
            "move_pct": str(m),
            "spot": str(s),
            "expiry_pnl_inr": str(expiry_pnl_inr(legs, s, lot_size, total_charges)),
        })
    return rows


def _rows_sorted(rows: Sequence[OptionChainRow]) -> list[OptionChainRow]:
    return sorted(rows, key=lambda r: r.strike)


def oi_profile(rows: Sequence[OptionChainRow]) -> dict[str, object]:
    if not rows:
        raise ValueError("chain is empty")
    rs = _rows_sorted(rows)
    support = max(rs, key=lambda r: r.pe_oi).strike
    resistance = max(rs, key=lambda r: r.ce_oi).strike
    analytics = compute_chain_analytics(rs)
    return {
        "strikes": [
            {
                "strike": str(r.strike),
                "ce_oi": r.ce_oi,
                "ce_change_oi": r.ce_change_oi,
                "pe_oi": r.pe_oi,
                "pe_change_oi": r.pe_change_oi,
            }
            for r in rs
        ],
        "support_strike_by_put_oi": str(support),
        "resistance_strike_by_call_oi": str(resistance),
        "pcr_oi": analytics["pcr_oi"],
        "max_pain_strike": analytics["max_pain_strike"],
    }


def iv_profile(rows: Sequence[OptionChainRow], *, spot: Decimal, underlying: str) -> dict[str, object]:
    if not rows:
        raise ValueError("chain is empty")
    step = INDEX_STRIKE_STEPS[underlying]
    rs = _rows_sorted(rows)
    by = {r.strike: r for r in rs}
    atm = (spot / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
    atm_row = by.get(atm)
    atm_iv = None
    if atm_row is not None:
        atm_iv = str(((atm_row.ce_iv_pct + atm_row.pe_iv_pct) / Decimal(2)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    skew = None
    put_row, call_row = by.get(atm - step), by.get(atm + step)
    if put_row is not None and call_row is not None:
        skew = str((put_row.pe_iv_pct - call_row.ce_iv_pct).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return {
        "atm_strike": str(atm),
        "atm_iv_pct": atm_iv,
        "skew_otm_put_minus_otm_call_iv_pts": skew,
        "strikes": [{"strike": str(r.strike), "ce_iv_pct": str(r.ce_iv_pct), "pe_iv_pct": str(r.pe_iv_pct)} for r in rs],
        "iv_percentile": None,
        "iv_percentile_note": "needs stored IV history; a single snapshot cannot give a percentile",
    }
