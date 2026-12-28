from __future__ import annotations

import unittest
from decimal import Decimal

from cost_and_tca import compute_nse_tca
from nse_desk.cost_calculator import (
    apply_slippage_and_round,
    calculate_leg_charges,
    compute_position_qty,
    estimate_charges,
    vix_risk_multiplier,
    vix_slippage_multiplier,
)


class TestMoneyAndCostLogic(unittest.TestCase):
    def test_leg_charges_parts_equal_total_all_segments_and_sides(self) -> None:
        cases = [
            ("EQ_INTRADAY", "BUY", Decimal("100000.00"), 1),
            ("EQ_INTRADAY", "SELL", Decimal("100000.00"), 1),
            ("NFO_OPTIONS", "BUY", Decimal("65000.00"), 1),
            ("NFO_OPTIONS", "SELL", Decimal("65000.00"), 1),
            ("BFO_OPTIONS", "BUY", Decimal("50000.00"), 2),
            ("BFO_OPTIONS", "SELL", Decimal("50000.00"), 2),
        ]
        line_keys = ("brokerage", "stt", "txn_charges", "stamp_duty", "sebi_fees", "ipft", "gst")
        for segment, action, turnover, orders in cases:
            res = calculate_leg_charges(segment, action, turnover, orders)
            self.assertIn("ipft", res)
            parts_sum = sum(res[k] for k in line_keys)
            self.assertEqual(
                parts_sum,
                res["total_charges"],
                f"Mismatch for {segment} {action}: parts={parts_sum} vs total={res['total_charges']}",
            )

    def test_leg_charges_zero_turnover_and_invalid_inputs(self) -> None:
        zero_res = calculate_leg_charges("EQ_INTRADAY", "BUY", Decimal("0"))
        self.assertEqual(zero_res["total_charges"], Decimal("0.00"))
        self.assertEqual(zero_res["ipft"], Decimal("0.00"))

        zero_orders = calculate_leg_charges("NFO_OPTIONS", "SELL", Decimal("50000"), num_orders=0)
        self.assertEqual(zero_orders["total_charges"], Decimal("0.00"))

        with self.assertRaises(ValueError):
            calculate_leg_charges("UNKNOWN_SEG", "BUY", Decimal("10000"))

        with self.assertRaises(ValueError):
            calculate_leg_charges("EQ_INTRADAY", "HOLD", Decimal("10000"))

    def test_estimate_charges_and_unified_tca_consistency(self) -> None:
        rt = estimate_charges("EQ_INTRADAY", Decimal("100000.00"), Decimal("101000.00"), num_orders=2)
        parts = sum(rt[k] for k in ("brokerage", "stt", "txn_charges", "stamp_duty", "sebi_fees", "ipft", "gst"))
        self.assertEqual(parts, rt["total_charges"])

        tca = compute_nse_tca(
            segment="NFO_OPTIONS",
            side="BUY",
            entry_price=Decimal("200.00"),
            exit_price=Decimal("240.00"),
            quantity=65,
        )
        self.assertEqual(tca.gross_pnl_inr, Decimal("2600.00"))
        self.assertEqual(tca.net_pnl_inr, tca.gross_pnl_inr - tca.total_charges_and_slippage_inr)

    def test_apply_slippage_and_round_percentage_options_and_vix(self) -> None:
        # Cheap option (₹20): 0.25% is ₹0.05 -> floor ₹0.10 applies
        cheap_buy = apply_slippage_and_round(Decimal("20.00"), "BUY", "NFO_OPTIONS")
        self.assertEqual(cheap_buy, Decimal("20.10"))

        # Expensive option (₹400): 0.25% is ₹1.00 > floor ₹0.10
        exp_buy = apply_slippage_and_round(Decimal("400.00"), "BUY", "NFO_OPTIONS")
        self.assertEqual(exp_buy, Decimal("401.00"))
        exp_sell = apply_slippage_and_round(Decimal("400.00"), "SELL", "NFO_OPTIONS")
        self.assertEqual(exp_sell, Decimal("399.00"))

        # High VIX (26 -> 2.00x multiplier) doubles option percentage slip (₹1.00 * 2 = ₹2.00)
        vix_buy = apply_slippage_and_round(Decimal("400.00"), "BUY", "NFO_OPTIONS", india_vix=Decimal("26"))
        self.assertEqual(vix_buy, Decimal("402.00"))

        # Equity 5 bps slippage with tick rounding
        eq_buy = apply_slippage_and_round(Decimal("1000.00"), "BUY", "EQ_INTRADAY")
        self.assertEqual(eq_buy, Decimal("1000.50"))
        eq_sell = apply_slippage_and_round(Decimal("1000.00"), "SELL", "EQ_INTRADAY", india_vix=Decimal("18"))
        self.assertEqual(eq_sell, Decimal("999.40"))

        # Sell floor protects minimum 1 tick (₹0.05)
        tiny_sell = apply_slippage_and_round(Decimal("0.05"), "SELL", "NFO_OPTIONS")
        self.assertEqual(tiny_sell, Decimal("0.05"))

        # Invalid action raises ValueError
        with self.assertRaises(ValueError):
            apply_slippage_and_round(Decimal("100.00"), "INVALID", "EQ_INTRADAY")
        with self.assertRaises(ValueError):
            apply_slippage_and_round(Decimal("100.00"), "INVALID", "NFO_OPTIONS")

    def test_compute_position_qty_sizing_lots_and_vix_scaling(self) -> None:
        # ₹1,00,00,000 capital, 1% risk = ₹1,00,000 budget; ₹40 risk/unit -> 2500 shares,
        # but the single-trade notional cap (15% of equity = ₹15,00,000) trims it to 1500.
        qty_eq = compute_position_qty(Decimal("10000000"), Decimal("1000"), Decimal("960"))
        self.assertEqual(qty_eq, 1500)
        # Without the cap the risk budget would have bought 2500 shares = ₹25,00,000 notional.
        qty_uncapped = compute_position_qty(
            Decimal("10000000"), Decimal("1000"), Decimal("960"), max_notional_pct=Decimal("1.00")
        )
        self.assertEqual(qty_uncapped, 2500)
        # A stop closer than the minimum distance is refused rather than sized up.
        self.assertEqual(
            compute_position_qty(Decimal("10000000"), Decimal("1000"), Decimal("999")), 0
        )

        # Lot-aligned sizing (lot_size=65): 2500 // 65 = 38 lots = 2470 qty
        qty_opt = compute_position_qty(Decimal("10000000"), Decimal("200"), Decimal("160"), lot_size=65)
        self.assertEqual(qty_opt, 2470)

        # VIX = 22 -> 0.50x risk multiplier -> ₹50,000 budget -> 1250 shares
        qty_vix = compute_position_qty(
            Decimal("10000000"), Decimal("1000"), Decimal("960"), india_vix=Decimal("22")
        )
        self.assertEqual(qty_vix, 1250)
        self.assertEqual(vix_risk_multiplier(Decimal("22")), Decimal("0.50"))
        self.assertEqual(vix_slippage_multiplier(Decimal("22")), Decimal("1.50"))

        # Zero equity or zero stop distance returns 0
        self.assertEqual(compute_position_qty(Decimal("0"), Decimal("100"), Decimal("95")), 0)
        self.assertEqual(compute_position_qty(Decimal("1000000"), Decimal("100"), Decimal("100")), 0)


if __name__ == "__main__":
    unittest.main()
