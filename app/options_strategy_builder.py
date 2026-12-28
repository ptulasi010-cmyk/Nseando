from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Literal

from cost_and_tca import compute_nse_tca
from smart_paper_desk import INDEX_LOT_SIZES, INDEX_STRIKE_STEPS


@dataclass(frozen=True, slots=True)
class OptionLegSpec:
    option_type: Literal["CE", "PE"]
    action: Literal["BUY", "SELL"]
    strike: Decimal
    lots: int
    premium: Decimal
    iv_pct: Decimal = Decimal("15.00")
    premium_source: str = "CHAIN"  # CHAIN | SAMPLE_CHAIN | BSM_MODEL | USER_INPUT


@dataclass(frozen=True, slots=True)
class OptionChainRow:
    strike: Decimal
    ce_oi: int
    ce_change_oi: int
    ce_iv_pct: Decimal
    ce_bid: Decimal
    ce_ask: Decimal
    pe_bid: Decimal
    pe_ask: Decimal
    pe_iv_pct: Decimal
    pe_change_oi: int
    pe_oi: int


@dataclass(frozen=True, slots=True)
class LegGreeks:
    delta: Decimal
    gamma: Decimal
    theta_per_day: Decimal
    vega_per_1pct_iv: Decimal


@dataclass(frozen=True, slots=True)
class MultiLegPayoffSummary:
    strategy_name: str
    underlying: str
    lot_size: int
    net_premium_per_unit: Decimal
    net_cashflow_inr: Decimal
    estimated_charges_inr: Decimal
    max_profit_inr: str
    max_loss_inr: str
    breakevens: list[Decimal]
    net_greeks: LegGreeks
    payoff_curve: list[dict[str, str]]
    pricing_basis: str = "UNKNOWN"


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _floor_px(v: Decimal) -> Decimal:
    px = v.quantize(Decimal("0.05"), rounding=ROUND_HALF_UP)
    return px if px >= Decimal("0.05") else Decimal("0.05")


def bsm_price(
    *,
    spot: Decimal,
    strike: Decimal,
    days_to_expiry: Decimal,
    iv_pct: Decimal,
    option_type: Literal["CE", "PE"],
    risk_free_rate: Decimal = Decimal("0.065"),
) -> Decimal:
    """
    Black-Scholes European option value. This is a MODEL price used only when no market quote exists.
    It is not a market quote and must be labelled BSM_MODEL wherever it is shown.
    """
    s, k = float(spot), float(strike)
    intrinsic = max(0.0, s - k) if option_type == "CE" else max(0.0, k - s)
    t = float(days_to_expiry) / 365.0
    if t <= 0 or s <= 0 or k <= 0:
        return _floor_px(Decimal(str(intrinsic)))
    sig = max(float(iv_pct) / 100.0, 1e-4)
    r = float(risk_free_rate)
    sqt = sig * math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * sig * sig) * t) / sqt
    d2 = d1 - sqt
    disc = math.exp(-r * t)
    if option_type == "CE":
        px = s * _norm_cdf(d1) - k * disc * _norm_cdf(d2)
    else:
        px = k * disc * _norm_cdf(-d2) - s * _norm_cdf(-d1)
    return _floor_px(Decimal(str(max(px, 0.0))))


def compute_bsm_leg_greeks(
    *,
    spot: Decimal,
    strike: Decimal,
    days_to_expiry: Decimal,
    iv_pct: Decimal,
    option_type: Literal["CE", "PE"],
    action: Literal["BUY", "SELL"],
    quantity: int,
    risk_free_rate: Decimal = Decimal("0.065"),
) -> LegGreeks:
    s = float(spot)
    k = float(strike)
    t = max(float(days_to_expiry) / 365.0, 1.0 / (365.0 * 24.0))
    sigma = max(float(iv_pct) / 100.0, 0.0001)
    r = float(risk_free_rate)

    sqrt_t = math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t

    if option_type == "CE":
        delta_u = _norm_cdf(d1)
        theta_annual = -(s * _norm_pdf(d1) * sigma) / (2.0 * sqrt_t) - r * k * math.exp(-r * t) * _norm_cdf(d2)
    else:
        delta_u = _norm_cdf(d1) - 1.0
        theta_annual = -(s * _norm_pdf(d1) * sigma) / (2.0 * sqrt_t) + r * k * math.exp(-r * t) * _norm_cdf(-d2)

    gamma_u = _norm_pdf(d1) / (s * sigma * sqrt_t)
    vega_1pct_u = (s * _norm_pdf(d1) * sqrt_t) / 100.0
    theta_day_u = theta_annual / 365.0

    sign = 1.0 if action == "BUY" else -1.0
    qty = float(quantity)
    return LegGreeks(
        delta=Decimal(str(sign * delta_u * qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        gamma=Decimal(str(sign * gamma_u * qty)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        theta_per_day=Decimal(str(sign * theta_day_u * qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        vega_per_1pct_iv=Decimal(str(sign * vega_1pct_u * qty)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
    )


def build_strategy_preset(
    *,
    preset: Literal[
        "BULL_CALL_SPREAD",
        "BEAR_PUT_SPREAD",
        "BULL_PUT_SPREAD",
        "BEAR_CALL_SPREAD",
        "LONG_STRADDLE",
        "SHORT_STRADDLE",
        "LONG_STRANGLE",
        "SHORT_STRANGLE",
        "IRON_CONDOR",
        "IRON_BUTTERFLY",
        "CALL_RATIO_SPREAD",
        "JADE_LIZARD",
    ],
    underlying: Literal["NIFTY", "BANKNIFTY"],
    spot_price: Decimal,
    lots: int = 1,
    chain_rows: list[OptionChainRow] | None = None,
    chain_source: str = "CHAIN",
    days_to_expiry: Decimal = Decimal("2.0"),
) -> list[OptionLegSpec]:
    """
    Legs are priced from chain_rows when a row exists for the strike (labelled chain_source).
    Otherwise the premium is a Black-Scholes model value labelled BSM_MODEL.
    """
    step = INDEX_STRIKE_STEPS[underlying]
    atm = (spot_price / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
    by_strike = {r.strike: r for r in (chain_rows or [])}

    def _prem(strike: Decimal, opt_type: Literal["CE", "PE"], action: Literal["BUY", "SELL"]) -> tuple[Decimal, Decimal, str]:
        row = by_strike.get(strike)
        if row is not None:
            if opt_type == "CE":
                px = row.ce_ask if action == "BUY" else row.ce_bid
                return px, row.ce_iv_pct, chain_source
            px = row.pe_ask if action == "BUY" else row.pe_bid
            return px, row.pe_iv_pct, chain_source
        iv = Decimal("14.80")
        px = bsm_price(spot=spot_price, strike=strike, days_to_expiry=days_to_expiry, iv_pct=iv, option_type=opt_type)
        return px, iv, "BSM_MODEL"

    legs_raw: list[tuple[Literal["CE", "PE"], Literal["BUY", "SELL"], Decimal]]
    if preset == "BULL_CALL_SPREAD":
        legs_raw = [("CE", "BUY", atm), ("CE", "SELL", atm + step * 2)]
    elif preset == "BEAR_PUT_SPREAD":
        legs_raw = [("PE", "BUY", atm), ("PE", "SELL", atm - step * 2)]
    elif preset == "BULL_PUT_SPREAD":
        legs_raw = [("PE", "SELL", atm - step * 2), ("PE", "BUY", atm - step * 4)]
    elif preset == "BEAR_CALL_SPREAD":
        legs_raw = [("CE", "SELL", atm + step * 2), ("CE", "BUY", atm + step * 4)]
    elif preset == "LONG_STRADDLE":
        legs_raw = [("CE", "BUY", atm), ("PE", "BUY", atm)]
    elif preset == "SHORT_STRADDLE":
        legs_raw = [("CE", "SELL", atm), ("PE", "SELL", atm)]
    elif preset == "LONG_STRANGLE":
        legs_raw = [("PE", "BUY", atm - step * 2), ("CE", "BUY", atm + step * 2)]
    elif preset == "SHORT_STRANGLE":
        legs_raw = [("PE", "SELL", atm - step * 2), ("CE", "SELL", atm + step * 2)]
    elif preset == "IRON_CONDOR":
        legs_raw = [
            ("PE", "SELL", atm - step * 2),
            ("PE", "BUY", atm - step * 4),
            ("CE", "SELL", atm + step * 2),
            ("CE", "BUY", atm + step * 4),
        ]
    elif preset == "IRON_BUTTERFLY":
        legs_raw = [
            ("PE", "SELL", atm),
            ("CE", "SELL", atm),
            ("PE", "BUY", atm - step * 2),
            ("CE", "BUY", atm + step * 2),
        ]
    elif preset == "CALL_RATIO_SPREAD":
        # 1x2 Bull Call Ratio Spread: Buy 1x ATM CE, Sell 2x (ATM + 2*step) CE
        p_buy, iv_buy, src_buy = _prem(atm, "CE", "BUY")
        p_sell, iv_sell, src_sell = _prem(atm + step * 2, "CE", "SELL")
        return [
            OptionLegSpec(option_type="CE", action="BUY", strike=atm, lots=lots, premium=p_buy, iv_pct=iv_buy, premium_source=src_buy),
            OptionLegSpec(option_type="CE", action="SELL", strike=atm + step * 2, lots=lots * 2, premium=p_sell, iv_pct=iv_sell, premium_source=src_sell),
        ]
    elif preset == "JADE_LIZARD":
        # Short put below spot + short call spread above spot
        legs_raw = [
            ("PE", "SELL", atm - step * 2),
            ("CE", "SELL", atm + step * 2),
            ("CE", "BUY", atm + step * 4),
        ]
    else:
        raise ValueError(f"Unsupported preset: {preset}")

    specs: list[OptionLegSpec] = []
    for opt_type, action, strike in legs_raw:
        px, iv, src = _prem(strike, opt_type, action)
        specs.append(
            OptionLegSpec(
                option_type=opt_type,
                action=action,
                strike=strike,
                lots=lots,
                premium=px,
                iv_pct=iv,
                premium_source=src,
            )
        )
    return specs


def analyze_multi_leg_strategy(
    *,
    strategy_name: str,
    underlying: Literal["NIFTY", "BANKNIFTY"],
    spot_price: Decimal,
    days_to_expiry: Decimal,
    legs: list[OptionLegSpec],
) -> MultiLegPayoffSummary:
    lot_size = INDEX_LOT_SIZES[underlying]
    step = INDEX_STRIKE_STEPS[underlying]

    net_prem_unit = Decimal("0.00")
    total_charges = Decimal("0.00")
    tot_delta = Decimal("0.00")
    tot_gamma = Decimal("0.0000")
    tot_theta = Decimal("0.00")
    tot_vega = Decimal("0.00")

    for leg in legs:
        qty = leg.lots * lot_size
        if leg.action == "BUY":
            net_prem_unit -= leg.premium * Decimal(leg.lots)
        else:
            net_prem_unit += leg.premium * Decimal(leg.lots)

        # Estimate round-trip NSE statutory + slippage drag per leg
        tca = compute_nse_tca(
            segment="NFO_OPTIONS",
            side=leg.action,
            entry_price=leg.premium,
            exit_price=leg.premium,
            quantity=qty,
            slippage_bps=Decimal("10.0"),
        )
        total_charges += tca.total_charges_and_slippage_inr

        g = compute_bsm_leg_greeks(
            spot=spot_price,
            strike=leg.strike,
            days_to_expiry=days_to_expiry,
            iv_pct=leg.iv_pct,
            option_type=leg.option_type,
            action=leg.action,
            quantity=qty,
        )
        tot_delta += g.delta
        tot_gamma += g.gamma
        tot_theta += g.theta_per_day
        tot_vega += g.vega_per_1pct_iv

    net_cashflow_inr = (net_prem_unit * Decimal(lot_size)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_charges = total_charges.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    strikes = [l.strike for l in legs]
    low_grid = min(strikes + [spot_price]) - step * Decimal("12")
    high_grid = max(strikes + [spot_price]) + step * Decimal("12")
    grid_step = max(Decimal("10"), step / Decimal("5"))

    points: list[tuple[Decimal, Decimal]] = []
    cur = low_grid
    while cur <= high_grid:
        pnl_inr = Decimal("0.00")
        for leg in legs:
            qty = Decimal(leg.lots * lot_size)
            intrinsic = max(Decimal("0.00"), cur - leg.strike) if leg.option_type == "CE" else max(Decimal("0.00"), leg.strike - cur)
            leg_pnl = (intrinsic - leg.premium) * qty if leg.action == "BUY" else (leg.premium - intrinsic) * qty
            pnl_inr += leg_pnl
        net_after_charges = (pnl_inr - total_charges).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        points.append((cur, net_after_charges))
        cur += grid_step

    breakevens: list[Decimal] = []
    for i in range(1, len(points)):
        s0, p0 = points[i - 1]
        s1, p1 = points[i]
        if p0 == Decimal("0.00"):
            breakevens.append(s0.quantize(Decimal("0.01")))
        elif (p0 < 0 and p1 > 0) or (p0 > 0 and p1 < 0):
            frac = abs(p0) / (abs(p0) + abs(p1))
            be = (s0 + (s1 - s0) * frac).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            breakevens.append(be)

    # Check tail slopes for unlimited profit / unlimited loss
    net_ce_qty = sum((l.lots if l.action == "BUY" else -l.lots) for l in legs if l.option_type == "CE")
    net_pe_qty = sum((l.lots if l.action == "BUY" else -l.lots) for l in legs if l.option_type == "PE")

    max_grid_pnl = max(p for _, p in points)
    min_grid_pnl = min(p for _, p in points)

    max_profit_str = "UNLIMITED" if net_ce_qty > 0 else f"{max_grid_pnl:.2f}"
    max_loss_str = "UNLIMITED" if (net_ce_qty < 0 or net_pe_qty < 0) else f"{min_grid_pnl:.2f}"

    # Sample ~15 clean payoff curve nodes around spot for UI charting
    atm = (spot_price / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * step
    curve_nodes = [
        {"spot": str(s), "net_pnl_inr": str(p)}
        for s, p in points
        if abs(s - atm) <= step * Decimal("7") and ((s - atm) % step == Decimal("0"))
    ]

    sources = {l.premium_source for l in legs}
    pricing_basis = next(iter(sources)) if len(sources) == 1 else "MIXED"

    return MultiLegPayoffSummary(
        pricing_basis=pricing_basis,
        strategy_name=strategy_name,
        underlying=underlying,
        lot_size=lot_size,
        net_premium_per_unit=net_prem_unit.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        net_cashflow_inr=net_cashflow_inr,
        estimated_charges_inr=total_charges,
        max_profit_inr=max_profit_str,
        max_loss_inr=max_loss_str,
        breakevens=breakevens,
        net_greeks=LegGreeks(
            delta=tot_delta.quantize(Decimal("0.01")),
            gamma=tot_gamma.quantize(Decimal("0.0001")),
            theta_per_day=tot_theta.quantize(Decimal("0.01")),
            vega_per_1pct_iv=tot_vega.quantize(Decimal("0.01")),
        ),
        payoff_curve=curve_nodes,
    )


def compute_chain_analytics(rows: list[OptionChainRow]) -> dict[str, object]:
    total_ce_oi = sum(r.ce_oi for r in rows)
    total_pe_oi = sum(r.pe_oi for r in rows)
    pcr = (
        (Decimal(total_pe_oi) / Decimal(total_ce_oi)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if total_ce_oi > 0
        else Decimal("0.00")
    )

    # Max Pain: strike minimizing total option-writer payout at expiry
    best_strike = rows[0].strike if rows else Decimal("0")
    min_pain = None
    for candidate in rows:
        k = candidate.strike
        pain = Decimal("0")
        for r in rows:
            if k > r.strike:
                pain += (k - r.strike) * Decimal(r.ce_oi)
            elif k < r.strike:
                pain += (r.strike - k) * Decimal(r.pe_oi)
        if min_pain is None or pain < min_pain:
            min_pain = pain
            best_strike = k

    return {
        "total_ce_oi": total_ce_oi,
        "total_pe_oi": total_pe_oi,
        "pcr_oi": str(pcr),
        "max_pain_strike": str(best_strike),
    }


def load_option_chain_csv(csv_path: str | Path) -> list[OptionChainRow]:
    path = Path(csv_path)
    out: list[OptionChainRow] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            out.append(
                OptionChainRow(
                    strike=Decimal(row["strike"]),
                    ce_oi=int(row["ce_oi"]),
                    ce_change_oi=int(row.get("ce_change_oi", "0")),
                    ce_iv_pct=Decimal(row["ce_iv_pct"]),
                    ce_bid=Decimal(row["ce_bid"]),
                    ce_ask=Decimal(row["ce_ask"]),
                    pe_bid=Decimal(row["pe_bid"]),
                    pe_ask=Decimal(row["pe_ask"]),
                    pe_iv_pct=Decimal(row["pe_iv_pct"]),
                    pe_change_oi=int(row.get("pe_change_oi", "0")),
                    pe_oi=int(row["pe_oi"]),
                )
            )
    return sorted(out, key=lambda r: r.strike)
