from __future__ import annotations

import importlib
import os
import sys
import types
import unittest
from decimal import Decimal as D
from unittest.mock import patch

from options_strategy_builder import (
    OptionChainRow, OptionLegSpec, analyze_multi_leg_strategy, bsm_price, build_strategy_preset,
)
from sensibull_features import expiry_pnl_inr, iv_profile, oi_profile, payoff_table, probability_of_profit

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_sensibull_features_secret_1234")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_sensibull_features_admin_token_123456")

SPOT = D("24500")
DTE = D("2")


def _legs(preset: str, chain=None, source="CHAIN"):
    return build_strategy_preset(preset=preset, underlying="NIFTY", spot_price=SPOT, chain_rows=chain,
                                 chain_source=source, days_to_expiry=DTE)


def _summary(legs):
    return analyze_multi_leg_strategy(strategy_name="t", underlying="NIFTY", spot_price=SPOT,
                                      days_to_expiry=DTE, legs=legs)


def _row(strike, ce_oi=1000, pe_oi=1000, ce_iv="15.00", pe_iv="15.00") -> OptionChainRow:
    return OptionChainRow(strike=D(strike), ce_oi=ce_oi, ce_change_oi=0, ce_iv_pct=D(ce_iv),
                          ce_bid=D("10"), ce_ask=D("11"), pe_bid=D("10"), pe_ask=D("11"),
                          pe_iv_pct=D(pe_iv), pe_change_oi=0, pe_oi=pe_oi)


class PricingTests(unittest.TestCase):
    def test_put_call_parity_holds_for_model_prices(self) -> None:
        for strike in ("24300", "24500", "24700"):
            c = bsm_price(spot=SPOT, strike=D(strike), days_to_expiry=D("30"), iv_pct=D("15"), option_type="CE")
            p = bsm_price(spot=SPOT, strike=D(strike), days_to_expiry=D("30"), iv_pct=D("15"), option_type="PE")
            import math
            rhs = float(SPOT) - float(D(strike)) * math.exp(-0.065 * 30 / 365)
            self.assertLess(abs(float(c) - float(p) - rhs), 0.1)

    def test_fallback_premiums_are_labelled_model_prices(self) -> None:
        legs = _legs("BULL_CALL_SPREAD")
        self.assertTrue(all(l.premium_source == "BSM_MODEL" for l in legs))
        self.assertEqual(_summary(legs).pricing_basis, "BSM_MODEL")

    def test_chain_and_sample_sources_are_labelled(self) -> None:
        chain = [_row("24400"), _row("24500"), _row("24600")]
        legs = _legs("BULL_CALL_SPREAD", chain=chain, source="SAMPLE_CHAIN")
        self.assertEqual({l.premium_source for l in legs}, {"SAMPLE_CHAIN"})
        self.assertEqual(_summary(legs).pricing_basis, "SAMPLE_CHAIN")

    def test_mixed_sources_reported_as_mixed(self) -> None:
        legs = _legs("BULL_CALL_SPREAD", chain=[_row("24500")], source="CHAIN")
        self.assertEqual(_summary(legs).pricing_basis, "MIXED")


class PresetTests(unittest.TestCase):
    def test_new_presets_have_expected_structure(self) -> None:
        expect = {
            "BULL_PUT_SPREAD": (2, {"PE"}),
            "BEAR_CALL_SPREAD": (2, {"CE"}),
            "LONG_STRANGLE": (2, {"CE", "PE"}),
            "SHORT_STRANGLE": (2, {"CE", "PE"}),
            "IRON_BUTTERFLY": (4, {"CE", "PE"}),
        }
        for preset, (n, types_) in expect.items():
            with self.subTest(preset=preset):
                legs = _legs(preset)
                self.assertEqual(len(legs), n)
                self.assertEqual({l.option_type for l in legs}, types_)

    def test_credit_spreads_collect_premium(self) -> None:
        self.assertGreater(_summary(_legs("BULL_PUT_SPREAD")).net_premium_per_unit, D("0"))
        self.assertGreater(_summary(_legs("BEAR_CALL_SPREAD")).net_premium_per_unit, D("0"))

    def test_strangles_are_out_of_the_money(self) -> None:
        for l in _legs("LONG_STRANGLE"):
            self.assertNotEqual(l.strike, D("24500"))


class ProbabilityOfProfitTests(unittest.TestCase):
    def _pop(self, preset, dte=DTE):
        legs = _legs(preset)
        s = _summary(legs)
        return probability_of_profit(legs=legs, spot=SPOT, days_to_expiry=dte, lot_size=65,
                                     total_charges=s.estimated_charges_inr)["pop"]

    def test_long_straddle_below_half_and_short_straddle_above(self) -> None:
        long_pop, short_pop = self._pop("LONG_STRADDLE"), self._pop("SHORT_STRADDLE")
        self.assertLess(long_pop, 0.5)
        self.assertGreater(short_pop, long_pop)
        self.assertGreater(short_pop, 0.5)
        self.assertTrue(0.0 <= long_pop <= 1.0 and 0.0 <= short_pop <= 1.0)

    def test_far_otm_credit_spread_has_high_probability(self) -> None:
        legs = [
            OptionLegSpec(option_type="PE", action="SELL", strike=D("22000"), lots=1, premium=D("40"), iv_pct=D("15")),
            OptionLegSpec(option_type="PE", action="BUY", strike=D("21900"), lots=1, premium=D("20"), iv_pct=D("15")),
        ]
        out = probability_of_profit(legs=legs, spot=SPOT, days_to_expiry=DTE, lot_size=65, total_charges=D("0"))
        self.assertGreater(out["pop"], 0.9)

    def test_zero_days_is_deterministic(self) -> None:
        out = probability_of_profit(legs=_legs("LONG_STRADDLE"), spot=SPOT, days_to_expiry=D("0"),
                                    lot_size=65, total_charges=D("0"))
        self.assertEqual(out["pop"], 0.0)
        self.assertEqual(out["method"], "EXPIRY_NOW_DETERMINISTIC")

    def test_pop_reports_model_method_and_no_legs_rejected(self) -> None:
        out = probability_of_profit(legs=_legs("IRON_CONDOR"), spot=SPOT, days_to_expiry=DTE, lot_size=65,
                                    total_charges=D("0"))
        self.assertIn("not a forecast", out["note"])
        with self.assertRaises(ValueError):
            probability_of_profit(legs=[], spot=SPOT, days_to_expiry=DTE, lot_size=65, total_charges=D("0"))


class PayoffTests(unittest.TestCase):
    def test_table_at_zero_move_matches_expiry_pnl(self) -> None:
        legs = _legs("BULL_CALL_SPREAD")
        s = _summary(legs)
        table = payoff_table(legs=legs, spot=SPOT, lot_size=65, total_charges=s.estimated_charges_inr)
        zero = next(r for r in table if r["move_pct"] == "0")
        self.assertEqual(D(zero["expiry_pnl_inr"]), expiry_pnl_inr(legs, SPOT, 65, s.estimated_charges_inr))

    def test_long_call_pnl_rises_with_spot(self) -> None:
        legs = [OptionLegSpec(option_type="CE", action="BUY", strike=D("24500"), lots=1, premium=D("100"))]
        table = payoff_table(legs=legs, spot=SPOT, lot_size=65, total_charges=D("0"))
        pnls = [D(r["expiry_pnl_inr"]) for r in table]
        self.assertEqual(pnls, sorted(pnls))

    def test_consistent_with_analysis_curve(self) -> None:
        legs = _legs("IRON_CONDOR")
        s = _summary(legs)
        for node in s.payoff_curve[:5]:
            spot = D(node["spot"])
            self.assertEqual(D(node["net_pnl_inr"]), expiry_pnl_inr(legs, spot, 65, s.estimated_charges_inr))


class ChainProfileTests(unittest.TestCase):
    def test_oi_profile_support_resistance_and_pcr(self) -> None:
        rows = [_row("24400", ce_oi=100, pe_oi=900), _row("24500", ce_oi=500, pe_oi=400),
                _row("24600", ce_oi=800, pe_oi=100)]
        out = oi_profile(rows)
        self.assertEqual(out["support_strike_by_put_oi"], "24400")
        self.assertEqual(out["resistance_strike_by_call_oi"], "24600")
        self.assertEqual(out["pcr_oi"], "1.00")  # total PE OI 1400 / total CE OI 1400
        self.assertEqual(len(out["strikes"]), 3)

    def test_iv_profile_atm_and_skew(self) -> None:
        # NIFTY strike step is 50: OTM put is 24450, OTM call is 24550
        rows = [_row("24450", pe_iv="18.00", ce_iv="12.00"), _row("24500", ce_iv="14.00", pe_iv="14.00"),
                _row("24550", pe_iv="13.00", ce_iv="15.00")]
        out = iv_profile(rows, spot=SPOT, underlying="NIFTY")
        self.assertEqual(out["atm_strike"], "24500")
        self.assertEqual(out["atm_iv_pct"], "14.00")
        self.assertEqual(out["skew_otm_put_minus_otm_call_iv_pts"], "3.00")  # 18 - 15
        self.assertIsNone(out["iv_percentile"])

    def test_profiles_reject_empty_chain(self) -> None:
        with self.assertRaises(ValueError):
            oi_profile([])
        with self.assertRaises(ValueError):
            iv_profile([], spot=SPOT, underlying="NIFTY")

    def test_profile_endpoints_refuse_without_real_snapshot(self) -> None:
        fake = types.ModuleType("fastapi")

        class _HTTPExc(Exception):
            def __init__(self, status_code=400, detail=""):
                self.status_code = status_code
                self.detail = detail

        fake.BackgroundTasks = object
        fake.Depends = lambda *a, **kw: None
        fake.FastAPI = lambda *a, **kw: types.SimpleNamespace(
            get=lambda *x, **y: (lambda f: f),
            post=lambda *x, **y: (lambda f: f),
            add_middleware=lambda *x, **y: None,
        )
        fake.Header = lambda **kw: None
        fake.HTTPException = _HTTPExc
        fake.Request = object
        fake.UploadFile = object
        resp = types.ModuleType("fastapi.responses")
        resp.FileResponse = object
        resp.HTMLResponse = object
        pyd = types.ModuleType("pydantic")

        class _BM:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        pyd.BaseModel = _BM
        pyd.Field = lambda default=None, **kw: default
        # main.py imports CORSMiddleware, so the stub fastapi must expose the middleware
        # package; a bare ModuleType is not a package and the import would fail.
        cors = types.ModuleType("fastapi.middleware.cors")

        class _FakeCORSMiddleware:
            def __init__(self, app, **kwargs):
                self.app = app

        cors.CORSMiddleware = _FakeCORSMiddleware
        middleware = types.ModuleType("fastapi.middleware")
        middleware.cors = cors
        fake.middleware = middleware
        with patch.dict(
            sys.modules,
            {
                "fastapi": fake,
                "fastapi.responses": resp,
                "fastapi.middleware": middleware,
                "fastapi.middleware.cors": cors,
                "pydantic": pyd,
            },
        ):
            app_main = importlib.reload(importlib.import_module("app.main"))
        from pathlib import Path
        # Only meaningful when no real snapshot exists in the project (it is not shipped).
        real = Path(app_main.__file__).resolve().parent.parent / "data_feeds" / "angel_one_nifty_option_chain.csv"
        if real.exists():
            self.skipTest("a real NIFTY snapshot exists in this checkout")
        with self.assertRaises(Exception) as cm:
            app_main.get_oi_profile("NIFTY")
        self.assertEqual(cm.exception.status_code, 404)
        self.assertEqual(cm.exception.detail, "NO_REAL_CHAIN_SNAPSHOT")


if __name__ == "__main__":
    unittest.main()
