from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from options_strategy_builder import (
    analyze_multi_leg_strategy,
    build_strategy_preset,
    compute_chain_analytics,
    load_option_chain_csv,
)


class OptionsStrategyBuilderTests(unittest.TestCase):
    def test_chain_csv_pcr_and_max_pain(self) -> None:
        csv_path = Path(__file__).resolve().parent.parent / "data_feeds" / "sample_nifty_option_chain.csv"
        rows = load_option_chain_csv(csv_path)
        self.assertEqual(len(rows), 9)
        analytics = compute_chain_analytics(rows)
        self.assertEqual(analytics["pcr_oi"], "1.09")
        self.assertEqual(analytics["max_pain_strike"], "24500")

    def test_iron_condor_payoff_breakevens_and_greeks(self) -> None:
        csv_path = Path(__file__).resolve().parent.parent / "data_feeds" / "sample_nifty_option_chain.csv"
        rows = load_option_chain_csv(csv_path)
        legs = build_strategy_preset(
            preset="IRON_CONDOR",
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            lots=2,
            chain_rows=rows,
        )
        self.assertEqual(len(legs), 4)
        summary = analyze_multi_leg_strategy(
            strategy_name="IRON_CONDOR",
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            days_to_expiry=Decimal("2.0"),
            legs=legs,
        )
        # Net credit collected after NSE charges & slippage; bounded max profit & max loss; 2 breakevens
        self.assertGreater(summary.net_cashflow_inr, Decimal("0.00"))
        self.assertNotEqual(summary.max_profit_inr, "UNLIMITED")
        self.assertNotEqual(summary.max_loss_inr, "UNLIMITED")
        self.assertEqual(len(summary.breakevens), 2)
        # Short wings have positive daily theta decay and negative vega
        self.assertGreater(summary.net_greeks.theta_per_day, Decimal("0.00"))
        self.assertLess(summary.net_greeks.vega_per_1pct_iv, Decimal("0.00"))

    def test_long_straddle_has_unlimited_profit_and_positive_vega(self) -> None:
        legs = build_strategy_preset(
            preset="LONG_STRADDLE",
            underlying="BANKNIFTY",
            spot_price=Decimal("52000.00"),
            lots=1,
        )
        summary = analyze_multi_leg_strategy(
            strategy_name="LONG_STRADDLE",
            underlying="BANKNIFTY",
            spot_price=Decimal("52000.00"),
            days_to_expiry=Decimal("3.0"),
            legs=legs,
        )
        self.assertEqual(summary.lot_size, 30)
        self.assertEqual(summary.max_profit_inr, "UNLIMITED")
        self.assertNotEqual(summary.max_loss_inr, "UNLIMITED")
        self.assertGreater(summary.net_greeks.vega_per_1pct_iv, Decimal("0.00"))



    def test_ratio_spread_and_jade_lizard_presets(self) -> None:
        ratio_legs = build_strategy_preset(
            preset="CALL_RATIO_SPREAD",
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            lots=1,
        )
        self.assertEqual(len(ratio_legs), 2)
        self.assertEqual(ratio_legs[0].lots, 1)
        self.assertEqual(ratio_legs[1].lots, 2)
        ratio_sum = analyze_multi_leg_strategy(
            strategy_name="CALL_RATIO_SPREAD",
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            days_to_expiry=Decimal("2.0"),
            legs=ratio_legs,
        )
        self.assertEqual(ratio_sum.max_loss_inr, "UNLIMITED")

        jl_legs = build_strategy_preset(
            preset="JADE_LIZARD",
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            lots=1,
        )
        self.assertEqual(len(jl_legs), 3)
        jl_sum = analyze_multi_leg_strategy(
            strategy_name="JADE_LIZARD",
            underlying="NIFTY",
            spot_price=Decimal("24500.00"),
            days_to_expiry=Decimal("2.0"),
            legs=jl_legs,
        )
        self.assertEqual(jl_sum.max_loss_inr, "UNLIMITED")
        self.assertGreater(jl_sum.net_greeks.theta_per_day, Decimal("0.00"))

    def test_paper_execute_endpoint_consumes_options_quota(self) -> None:
        import sys, types
        from unittest.mock import patch

        class _DummyTasks:
            def add_task(self, *args, **kwargs):
                return None

        fake_fastapi = types.ModuleType("fastapi")
        fake_fastapi.BackgroundTasks = _DummyTasks
        fake_fastapi.FastAPI = lambda *a, **kw: types.SimpleNamespace(
            get=lambda *x, **y: (lambda f: f),
            post=lambda *x, **y: (lambda f: f),
            add_middleware=lambda *x, **y: None,
        )
        fake_fastapi.Header = lambda **kw: None
        fake_fastapi.Depends = lambda *a, **kw: None
        # main.py imports CORSMiddleware; the stub has to provide the middleware package.
        fake_cors = types.ModuleType("fastapi.middleware.cors")

        class _FakeCORSMiddleware:
            def __init__(self, app, **kwargs):
                self.app = app

        fake_cors.CORSMiddleware = _FakeCORSMiddleware
        fake_middleware = types.ModuleType("fastapi.middleware")
        fake_middleware.cors = fake_cors
        fake_fastapi.middleware = fake_middleware
        fake_fastapi.Request = object
        class _HTTPExc(Exception):
            def __init__(self, status_code=400, detail=""):
                self.status_code = status_code
                self.detail = detail
        fake_fastapi.HTTPException = _HTTPExc

        fake_responses = types.ModuleType("fastapi.responses")
        fake_responses.FileResponse = object

        fake_pydantic = types.ModuleType("pydantic")
        fake_pydantic.BaseModel = object
        fake_pydantic.Field = lambda default=None, **kw: default

        with patch.dict(sys.modules, {
        "fastapi": fake_fastapi,
        "fastapi.responses": fake_responses,
        "fastapi.middleware": fake_middleware,
        "fastapi.middleware.cors": fake_cors,
        "pydantic": fake_pydantic,
    }):
            import importlib
            import main as app_main
            importlib.reload(app_main)
            app_main.desk.stabilizer.bucket_counts.clear()
            req = types.SimpleNamespace(
                strategy_name="LONG_STRADDLE",
                underlying="NIFTY",
                spot_price="24500.00",
                days_to_expiry="2.0",
                preset="LONG_STRADDLE",
                lots=1,
                legs=[],
            )
            body = app_main.paper_execute_options_strategy_endpoint(req, _DummyTasks())
            self.assertEqual(body["status"], "EXECUTED_PAPER_BASKET")
            self.assertEqual(body["quota"]["options_used"], 1)


def tearDownModule() -> None:
    """Leave sys.modules["main"] usable by later test modules.

    This module reloads main under stubbed fastapi/pydantic to test it without a server.
    The reload is not undone by patch.dict, so main stayed bound to the stub app and the
    TestClient tests that ran later failed with "'SimpleNamespace' object is not callable".
    """
    import importlib
    import sys

    if "main" in sys.modules:
        importlib.reload(sys.modules["main"])


if __name__ == "__main__":
    unittest.main()
