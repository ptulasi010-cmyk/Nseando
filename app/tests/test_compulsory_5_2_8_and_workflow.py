from __future__ import annotations

import importlib
import os
import sys
import types
import unittest
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_secret_5_2_8_1234567890")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_admin_5_2_8_1234567890")

from daily_workflow_reporter import build_full_day_workflow_report
from risk_engine import evaluate_market_regime
from smart_paper_desk import BUCKET_CAPS, TOTAL_DAILY_CAP, SmartPaperDesk

IST = ZoneInfo("Asia/Kolkata")


class Compulsory528AndWorkflowTests(unittest.TestCase):
    def test_01_desk_enforces_5_intraday_2_swing_8_option_buying(self) -> None:
        self.assertEqual(BUCKET_CAPS, {"INTRADAY": 5, "SWING": 2, "OPTIONS": 8})
        self.assertEqual(TOTAL_DAILY_CAP, 15)

        desk = SmartPaperDesk()
        ts = datetime(2026, 12, 3, 10, 0, tzinfo=IST)
        regime = evaluate_market_regime(india_vix=Decimal("14.0"), nifty_intraday_drawdown_pct=Decimal("0.2"))

        # 5 Intraday trades across distinct sectors allowed; 6th blocked
        for sym in ["RELIANCE", "HDFCBANK", "TCS", "SUNPHARMA", "TATAMOTORS"]:
            plan = desk.enter_equity_or_swing(
                bucket="INTRADAY",
                strategy_id="KULLAMAGI_ORB",
                symbol=sym,
                side="BUY",
                entry_price=Decimal("1000.00"),
                stop_price=Decimal("900.00"),
                timestamp=ts,
                atr_pct=Decimal("1.50"),
                regime=regime,
            )
            self.assertIsNotNone(plan)
        self.assertIsNone(
            desk.enter_equity_or_swing(
                bucket="INTRADAY",
                strategy_id="KULLAMAGI_ORB",
                symbol="ITCHOTELS",
                side="BUY",
                entry_price=Decimal("1000.00"),
                stop_price=Decimal("900.00"),
                timestamp=ts,
                atr_pct=Decimal("1.50"),
                regime=regime,
            )
        )

        # 2 Swing trades allowed; 3rd blocked
        for sym in ["INDHOTEL", "INFY"]:
            plan = desk.enter_equity_or_swing(
                bucket="SWING",
                strategy_id="SMA50_TREND_CONT_V1",
                symbol=sym,
                side="BUY",
                entry_price=Decimal("1000.00"),
                stop_price=Decimal("900.00"),
                timestamp=ts,
                atr_pct=Decimal("1.80"),
                regime=regime,
            )
            self.assertIsNotNone(plan)
        self.assertIsNone(
            desk.enter_equity_or_swing(
                bucket="SWING",
                strategy_id="SMA50_TREND_CONT_V1",
                symbol="ICICIBANK",
                side="BUY",
                entry_price=Decimal("1000.00"),
                stop_price=Decimal("900.00"),
                timestamp=ts,
                atr_pct=Decimal("1.80"),
                regime=regime,
            )
        )

        # 8 Option Buying trades allowed; 9th blocked
        for idx in range(8):
            opt = desk.enter_option_buy(
                underlying="NIFTY",
                spot_price=Decimal("24500.00"),
                signal_side="BUY" if idx % 2 == 0 else "SELL",
                expiry_date="2026-12-03",
                expiry_code="26D03",
                is_expiry_day=False,
                bid_premium=Decimal("119.50"),
                ask_premium=Decimal("120.00"),
                iv_pct=Decimal("15.00"),
                timestamp=ts,
                regime=regime,
            )
            self.assertIsNotNone(opt)
        self.assertIsNone(
            desk.enter_option_buy(
                underlying="NIFTY",
                spot_price=Decimal("24500.00"),
                signal_side="BUY",
                expiry_date="2026-12-03",
                expiry_code="26D03",
                is_expiry_day=False,
                bid_premium=Decimal("119.50"),
                ask_premium=Decimal("120.00"),
                iv_pct=Decimal("15.00"),
                timestamp=ts,
                regime=regime,
            )
        )

        snap = desk.snapshot(ts.date())
        self.assertEqual(snap["intraday_used"], 5)
        self.assertEqual(snap["swing_used"], 2)
        self.assertEqual(snap["options_used"], 8)
        self.assertEqual(snap["total_used"], 15)
        self.assertTrue(snap["compulsory_target_met"])
        self.assertTrue(snap["option_buying_only"])

    def test_02_strategy_builder_and_daily_workflow_report(self) -> None:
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

        with patch.dict(
            sys.modules,
            {
        "fastapi": fake_fastapi,
        "fastapi.responses": fake_responses,
        "fastapi.middleware": fake_middleware,
        "fastapi.middleware.cors": fake_cors,
        "pydantic": fake_pydantic,
    },
        ):
            import main as app_main

            importlib.reload(app_main)
            app_main.desk.stabilizer.bucket_counts.clear()

            # Reject short option strategy
            req_sell = types.SimpleNamespace(
                strategy_name="SHORT_STRADDLE",
                underlying="NIFTY",
                spot_price="24500.00",
                days_to_expiry="2.0",
                preset="SHORT_STRADDLE",
                lots=1,
                legs=[],
            )
            with self.assertRaises(_HTTPExc) as ctx:
                app_main.paper_execute_options_strategy_endpoint(req_sell, _DummyTasks())
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIn("COMPULSORY_OPTION_BUYING_ONLY", ctx.exception.detail)

            # Allow option buying strategy
            req_buy = types.SimpleNamespace(
                strategy_name="LONG_STRADDLE",
                underlying="NIFTY",
                spot_price="24500.00",
                days_to_expiry="2.0",
                preset="LONG_STRADDLE",
                lots=1,
                legs=[],
            )
            body = app_main.paper_execute_options_strategy_endpoint(req_buy, _DummyTasks())
            self.assertEqual(body["quota"]["options_cap"], 8)
            self.assertEqual(body["quota"]["swing_cap"], 2)
            self.assertEqual(body["quota"]["intraday_cap"], 5)

        # Verify full day workflow report (premarket news + 5I/2S/8O-Buy + day-end reasoning)
        trades = (
            [{"bucket": "INTRADAY", "trade_type": "INTRADAY_LONG", "strategy_id": "KULLAMAGI_ORB", "symbol": f"I{i}", "entry_price": "100", "exit_price": "104", "net_pnl_inr": "1200.00", "exit_reason": "TARGET_HIT"} for i in range(5)]
            + [{"bucket": "SWING", "trade_type": "SWING_LONG", "strategy_id": "SMA50_TREND_CONT_V1", "symbol": f"S{i}", "entry_price": "200", "exit_price": "208", "net_pnl_inr": "2400.00", "exit_reason": "TARGET_HIT"} for i in range(2)]
            + [{"bucket": "OPTIONS", "trade_type": "OPTION_BUY_CE", "strategy_id": "INDEX_ORB_CE_OPTION", "symbol": f"NIFTY26D0324500CE", "entry_price": "120", "exit_price": "150", "net_pnl_inr": "1800.00", "exit_reason": "TARGET_HIT"} for i in range(8)]
        )
        rep = build_full_day_workflow_report(
            desk=SmartPaperDesk(),
            trade_date=date(2026, 12, 3),
            premarket_news=[{"headline": "RBI MPC liquidity VRR scheduled", "symbol": "HDFCBANK", "sector": "BANKING", "bias": "NEUTRAL", "catalyst_tag": "MACRO"}],
            executed_trades=trades,
        )
        self.assertEqual(rep["mode"], "PAPER_ONLY")
        self.assertEqual(len(rep["premarket_news_scan"]), 1)
        self.assertEqual(len(rep["day_trade_execution_ledger"]), 15)
        self.assertTrue(rep["day_end_result_and_reasoning"]["compulsory_plan"]["compulsory_mix_complete"])
        self.assertEqual(rep["day_end_result_and_reasoning"]["net_pnl_inr"], "25200.00")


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
