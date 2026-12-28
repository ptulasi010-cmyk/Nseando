from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN

from risk_limits import MAX_SINGLE_TRADE_NOTIONAL_PCT, MIN_STOP_DISTANCE_PCT

# Exchange transaction charge schedules (verify against NSE/BSE circulars before relying on P&L):
# - NSE Cash / Intraday Equity: 0.00297% (0.0000297) per NSE revised circular; legacy 0.00322% (0.0000322)
# - NSE Index Options (NFO_OPTIONS): 0.03503% (0.0003503) on premium
# - BSE Index Options (BFO_OPTIONS): 0.0325% (0.000325) on premium
# - STT on sale of options: 0.15% (0.0015) w.e.f. April 1, 2026 (NSE Circular 02/2026); legacy 0.10% (0.001)
EQ_INTRADAY_TXN_RATE = Decimal("0.0000297")
NFO_OPTIONS_TXN_RATE = Decimal("0.0003503")
BFO_OPTIONS_TXN_RATE = Decimal("0.000325")


def vix_slippage_multiplier(india_vix: Decimal | None) -> Decimal:
    """Widens modeled slippage during elevated India VIX regimes to reflect wider bid-ask spreads."""
    if india_vix is None or india_vix <= Decimal("15"):
        return Decimal("1.00")
    if india_vix <= Decimal("20"):
        return Decimal("1.25")
    if india_vix <= Decimal("25"):
        return Decimal("1.50")
    return Decimal("2.00")


def apply_slippage_and_round(
    raw_price: Decimal,
    order_action: str,  # "BUY" or "SELL"
    segment: str = "EQ_INTRADAY",
    eq_slippage_bps: Decimal = Decimal("5"),
    opt_slippage_pct: Decimal = Decimal("0.0025"),
    opt_slippage_floor: Decimal = Decimal("0.10"),
    opt_slippage_flat: Decimal | None = None,
    tick_size: Decimal = Decimal("0.05"),
    india_vix: Decimal | None = None,
) -> Decimal:
    """
    Applies adverse slippage on BOTH entries and exits:
    - Options (`NFO_OPTIONS`, `BFO_OPTIONS`): percentage-based `max(opt_slippage_pct * raw_price, opt_slippage_floor)`
      scaled by VIX multiplier (unless an explicit legacy `opt_slippage_flat` override is passed).
    - Equities (`EQ_INTRADAY`): 5 bps adverse slippage scaled by VIX multiplier.
    Rounds to valid exchange tick (₹0.05) using ROUND_HALF_UP.
    """
    slip_mult = vix_slippage_multiplier(india_vix)
    if segment in ("NFO_OPTIONS", "BFO_OPTIONS"):
        if opt_slippage_flat is not None:
            base_opt_slip = opt_slippage_flat
        else:
            base_opt_slip = max(raw_price * opt_slippage_pct, opt_slippage_floor)
        eff_opt_slip = base_opt_slip * slip_mult
        if order_action == "BUY":
            slipped = raw_price + eff_opt_slip
        elif order_action == "SELL":
            slipped = max(tick_size, raw_price - eff_opt_slip)
        else:
            raise ValueError(f"Invalid order_action: {order_action}")
    else:
        bps_frac = (eq_slippage_bps * slip_mult) / Decimal("10000")
        if order_action == "BUY":
            slipped = raw_price * (Decimal("1") + bps_frac)
        elif order_action == "SELL":
            slipped = raw_price * (Decimal("1") - bps_frac)
        else:
            raise ValueError(f"Invalid order_action: {order_action}")

    ticks = (slipped / tick_size).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return (ticks * tick_size).quantize(Decimal("0.05"))


def calculate_leg_charges(
    segment: str,      # "EQ_INTRADAY" | "EQ_DELIVERY" | "NFO_OPTIONS" | "BFO_OPTIONS"
    order_action: str, # "BUY" | "SELL"
    turnover: Decimal,
    num_orders: int = 1,
) -> dict[str, Decimal]:
    """
    Statutory charges for a SINGLE leg (entry OR exit) rounded to paise (0.01).
    Includes `ipft` as an explicit line item and computes `total_charges` as the exact sum
    of all rounded line items so parts always reconcile to `total_charges`.
    """
    if turnover <= Decimal("0") or num_orders <= 0:
        zero = Decimal("0.00")
        return {
            "brokerage": zero,
            "stt": zero,
            "txn_charges": zero,
            "stamp_duty": zero,
            "sebi_fees": zero,
            "ipft": zero,
            "gst": zero,
            "total_charges": zero,
        }

    is_buy = order_action == "BUY"
    is_sell = order_action == "SELL"
    if not (is_buy or is_sell):
        raise ValueError(f"Invalid order_action: {order_action}")

    if segment == "EQ_INTRADAY":
        per_order_val = turnover / Decimal(num_orders)
        brokerage = min(Decimal("20"), per_order_val * Decimal("0.0003")) * Decimal(num_orders)
        stt = (turnover * Decimal("0.00025")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_sell else Decimal("0.00")
        txn_charges = turnover * EQ_INTRADAY_TXN_RATE
        stamp_duty = (turnover * Decimal("0.00003")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_buy else Decimal("0.00")
        ipft = turnover * Decimal("0.000001")
    elif segment == "EQ_DELIVERY":
        # Delivery equity: STT 0.1% on BOTH legs, stamp duty 0.015% on the buy leg only.
        # Needed because the SWING strategies hold overnight; charging them as intraday
        # understated STT by 4x on the buy side and priced a square-off they do not have.
        per_order_val = turnover / Decimal(num_orders)
        brokerage = min(Decimal("20"), per_order_val * Decimal("0.0003")) * Decimal(num_orders)
        stt = (turnover * Decimal("0.0010")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        txn_charges = turnover * EQ_INTRADAY_TXN_RATE
        stamp_duty = (turnover * Decimal("0.00015")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_buy else Decimal("0.00")
        ipft = turnover * Decimal("0.000001")
    elif segment in ("NFO_OPTIONS", "BFO_OPTIONS"):
        brokerage = Decimal("20") * Decimal(num_orders)
        stt = (turnover * Decimal("0.0015")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_sell else Decimal("0.00")
        txn_rate = NFO_OPTIONS_TXN_RATE if segment == "NFO_OPTIONS" else BFO_OPTIONS_TXN_RATE
        txn_charges = turnover * txn_rate
        stamp_duty = (turnover * Decimal("0.00003")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if is_buy else Decimal("0.00")
        ipft = turnover * Decimal("0.000005")
    else:
        raise ValueError(f"Unsupported segment: {segment}")

    sebi_fees = turnover * Decimal("0.000001")
    gst = (brokerage + txn_charges + sebi_fees) * Decimal("0.18")

    brokerage_q = brokerage.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    txn_q = txn_charges.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    sebi_q = sebi_fees.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ipft_q = ipft.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    gst_q = gst.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total = (brokerage_q + stt + txn_q + stamp_duty + sebi_q + ipft_q + gst_q).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return {
        "brokerage": brokerage_q,
        "stt": stt,
        "txn_charges": txn_q,
        "stamp_duty": stamp_duty,
        "sebi_fees": sebi_q,
        "ipft": ipft_q,
        "gst": gst_q,
        "total_charges": total,
    }


def estimate_charges(
    segment: str,
    buy_value: Decimal,
    sell_value: Decimal,
    num_orders: int = 2,
) -> dict[str, Decimal]:
    """Backward-compatible round-trip charge estimator exported by engine_v2."""
    buy_c = calculate_leg_charges(segment, "BUY", buy_value, max(1, num_orders // 2))
    sell_c = calculate_leg_charges(segment, "SELL", sell_value, max(1, num_orders - max(1, num_orders // 2)))
    return {
        k: (buy_c[k] + sell_c[k]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for k in buy_c
    }


def vix_risk_multiplier(india_vix: Decimal | None) -> Decimal:
    """Scales risk allocation down during elevated volatility regimes."""
    if india_vix is None or india_vix <= Decimal("15"):
        return Decimal("1.00")
    if india_vix <= Decimal("20"):
        return Decimal("0.75")
    if india_vix <= Decimal("25"):
        return Decimal("0.50")
    return Decimal("0.25")


def compute_position_qty(
    current_equity: Decimal,
    entry_price: Decimal,
    sl_price: Decimal,
    risk_pct: Decimal = Decimal("0.01"),
    lot_size: int = 1,
    india_vix: Decimal | None = None,
    max_notional_pct: Decimal = MAX_SINGLE_TRADE_NOTIONAL_PCT,
    min_stop_pct: Decimal = MIN_STOP_DISTANCE_PCT,
    max_notional_inr: Decimal | None = None,
) -> int:
    """Dynamic sizing from live current_equity * VIX multiplier in whole lot multiples.

    Three caps apply, in this order:

    1. a minimum stop distance, so a stop a few paise from entry cannot inflate the size;
    2. the risk budget (equity * risk_pct * VIX multiplier);
    3. a notional cap, `max_notional_inr` or `max_notional_pct` of equity.

    Before v7.1.1 there was no notional cap and no minimum stop distance, so an ORB
    breakout with a 0.25% stop sized four times capital into one position.
    """
    per_unit_risk = abs(entry_price - sl_price)
    if current_equity <= Decimal("0") or per_unit_risk <= Decimal("0") or entry_price <= Decimal("0"):
        return 0

    if (per_unit_risk / entry_price * Decimal("100")) < min_stop_pct:
        return 0

    effective_risk_pct = risk_pct * vix_risk_multiplier(india_vix)
    risk_budget = current_equity * effective_risk_pct
    raw_units = int((risk_budget / per_unit_risk).to_integral_value(rounding=ROUND_DOWN))
    if raw_units <= 0:
        return 0

    notional_cap = (
        max_notional_inr
        if max_notional_inr is not None
        else (current_equity * max_notional_pct).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    )
    if Decimal(raw_units) * entry_price > notional_cap:
        raw_units = int((notional_cap / entry_price).to_integral_value(rounding=ROUND_DOWN))
        if raw_units <= 0:
            return 0

    if lot_size <= 1:
        return max(0, raw_units)
    lots = raw_units // lot_size
    return lots * lot_size


def split_three_target_lots(total_qty: int, lot_size: int) -> tuple[int, int, int]:
    """Splits total_qty into lot-aligned (tp1_qty, tp2_qty, tp3_qty) ~33% / 33% / 34%."""
    lot = max(1, lot_size)
    lots = total_qty // lot
    if lots <= 0:
        return 0, 0, 0
    if lots == 1:
        return 0, 0, lot
    if lots == 2:
        return lot, 0, lot
    q1_lots = lots // 3
    q2_lots = lots // 3
    q3_lots = lots - q1_lots - q2_lots
    return q1_lots * lot, q2_lots * lot, q3_lots * lot
