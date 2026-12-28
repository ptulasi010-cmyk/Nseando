"""
Exercises the FastAPI route functions with a stubbed fastapi module, so this runs without FastAPI installed.
It checks wiring: lifecycle load and save, and the equity exit path that releases sector exposure.
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_webhook_secret_key_min_12_chars")

IST = ZoneInfo("Asia/Kolkata")


class _DummyTasks:
    def add_task(self, *args, **kwargs):
        return None


def _stub_modules() -> dict:
    fake_fastapi = types.ModuleType("fastapi")
    fake_fastapi.BackgroundTasks = _DummyTasks
    fake_fastapi.FastAPI = lambda *a, **kw: types.SimpleNamespace(
        get=lambda *x, **y: (lambda f: f), post=lambda *x, **y: (lambda f: f),
        add_middleware=lambda *x, **y: None)
    fake_fastapi.Header = lambda **kw: None
    fake_fastapi.Depends = lambda *a, **kw: None
    # main.py imports CORSMiddleware; the stub has to provide the middleware package too.
    fake_cors = types.ModuleType("fastapi.middleware.cors")

    class _FakeCORSMiddleware:
        def __init__(self, app, **kwargs):
            self.app = app

    fake_cors.CORSMiddleware = _FakeCORSMiddleware
    fake_middleware = types.ModuleType("fastapi.middleware")
    fake_middleware.cors = fake_cors
    fake_fastapi.middleware = fake_middleware

    class _HTTPExc(Exception):
        def __init__(self, status_code=400, detail=""):
            self.status_code = status_code
            self.detail = detail

    fake_fastapi.HTTPException = _HTTPExc
    fake_fastapi.Request = object
    fake_fastapi.UploadFile = object
    fake_responses = types.ModuleType("fastapi.responses")
    fake_responses.FileResponse = object
    fake_responses.HTMLResponse = object
    fake_pydantic = types.ModuleType("pydantic")
    fake_pydantic.BaseModel = object
    fake_pydantic.Field = lambda *a, **kw: None
    return {
        "fastapi": fake_fastapi,
        "fastapi.responses": fake_responses,
        "fastapi.middleware": fake_middleware,
        "fastapi.middleware.cors": fake_cors,
        "pydantic": fake_pydantic,
    }


class AdminAuthTests(unittest.TestCase):
    TOKEN = "admin_test_token_0123456789abcdef"

    def _load(self):
        import importlib

        with patch.dict(sys.modules, _stub_modules()), patch.dict(os.environ, {"PAPER_ADMIN_TOKEN": self.TOKEN}):
            import main as app_main

            stubbed = importlib.reload(app_main)
        # Reload once more with the real packages in place: sys.modules["main"] is shared with
        # every later test module, and leaving it holding the stub app broke the TestClient
        # tests ("'types.SimpleNamespace' object is not callable").
        importlib.reload(stubbed)
        return stubbed

    def _req(self, path):
        return types.SimpleNamespace(url=types.SimpleNamespace(path=path))

    def test_protected_route_rejects_missing_and_wrong_token(self) -> None:
        app_main = self._load()
        with patch.dict(os.environ, {"PAPER_ADMIN_TOKEN": self.TOKEN}):
            for tok in (None, "", "wrong-token-value-that-is-long-enough"):
                with self.assertRaises(Exception) as cm:
                    app_main.require_admin_token(self._req("/api/v5/lifecycle/state"), tok)
                self.assertEqual(cm.exception.status_code, 401)

    def test_protected_route_accepts_correct_token(self) -> None:
        app_main = self._load()
        with patch.dict(os.environ, {"PAPER_ADMIN_TOKEN": self.TOKEN}):
            self.assertIsNone(app_main.require_admin_token(self._req("/api/v5/lifecycle/state"), self.TOKEN))

    def test_public_paths_need_no_admin_token(self) -> None:
        app_main = self._load()
        with patch.dict(os.environ, {"PAPER_ADMIN_TOKEN": self.TOKEN}):
            for path in ("/", "/manifest.json", "/api/v5/webhooks/tradingview"):
                self.assertIsNone(app_main.require_admin_token(self._req(path), None))

    def test_missing_or_weak_admin_token_fails_closed(self) -> None:
        app_main = self._load()
        for env in ({}, {"PAPER_ADMIN_TOKEN": "short"}, {"PAPER_ADMIN_TOKEN": "changeme"}):
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaises(RuntimeError):
                    app_main.resolve_admin_token()
                with self.assertRaises(Exception) as cm:
                    app_main.require_admin_token(self._req("/api/v5/lifecycle/state"), "anything")
                self.assertEqual(cm.exception.status_code, 503)

    def test_comparison_is_constant_time_function(self) -> None:
        import inspect
        app_main = self._load()
        self.assertIn("compare_digest", inspect.getsource(app_main.require_admin_token))


class AppWiringTests(unittest.TestCase):
    def _load_app(self):
        import importlib

        mods = _stub_modules()
        with patch.dict(sys.modules, mods):
            import main as app_main

            return importlib.reload(app_main)

    def test_equity_exit_releases_sector_and_persists(self) -> None:
        app_main = self._load_app()
        from backtest_engine import OhlcvBar  # noqa: F401  (ensures sibling modules import cleanly)
        from risk_engine import PortfolioStabilizer

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "lifecycle_state.json"
            app_main.LIFECYCLE_STATE_PATH = state
            app_main.desk.stabilizer = PortfolioStabilizer()
            mgr = app_main.lifecycle_manager
            mgr.trades.clear()
            mgr.signal_to_trade_id.clear()
            app_main.desk.stabilizer.bucket_counts.clear()

            app_main.desk.stabilizer.reserve_sector("ENERGY", Decimal("500000.00"))
            mgr.desk = app_main.desk
            mgr.open_trade(
                trade_id="EQ-1", signal_id="sig-eq-1", symbol="RELIANCE", sector="ENERGY", bucket="INTRADAY",
                strategy_id="KULLAMAGI_ORB", side="BUY", entry_price=Decimal("1000.00"),
                stop_price=Decimal("980.00"), target_price=Decimal("1080.00"), quantity=500,
                entry_timestamp=datetime(2026, 12, 2, 9, 45, tzinfo=IST),
            )
            req = types.SimpleNamespace(
                trade_id="EQ-1", symbol="RELIANCE", strategy_id="KULLAMAGI_ORB", segment="EQUITY_INTRADAY",
                side="BUY", quantity=500, entry_price="1000.00", exit_price="1040.00", exit_reason="TARGET_HIT",
            )
            res = app_main.exit_equity_paper_trade(req, _DummyTasks())

            self.assertEqual(mgr.trades["EQ-1"].status, "CLOSED")
            self.assertNotIn("ENERGY", app_main.desk.stabilizer.sector_notional)
            self.assertTrue(res["is_win"])
            self.assertTrue(state.exists())

    def test_startup_restores_state_and_missing_file_is_clean_start(self) -> None:
        app_main = self._load_app()
        from risk_engine import PortfolioStabilizer

        with tempfile.TemporaryDirectory() as tmp:
            app_main.LIFECYCLE_STATE_PATH = Path(tmp) / "absent.json"
            app_main.desk.stabilizer = PortfolioStabilizer()
            app_main._load_lifecycle_state()  # no file: must not raise
            self.assertEqual(app_main.desk.stabilizer.sector_notional, {})

            mgr = app_main.lifecycle_manager
            mgr.trades.clear()
            mgr.signal_to_trade_id.clear()
            app_main.desk.stabilizer.reserve_sector("BANKING", Decimal("300000.00"))
            mgr.open_trade(
                trade_id="EQ-2", signal_id="sig-eq-2", symbol="HDFCBANK", sector="BANKING", bucket="SWING",
                strategy_id="SCHWARTZ_BREADTH_MOMENTUM", side="BUY", entry_price=Decimal("1500.00"),
                stop_price=Decimal("1470.00"), target_price=Decimal("1560.00"), quantity=200,
                entry_timestamp=datetime(2026, 12, 2, 10, 0, tzinfo=IST),
            )
            app_main.LIFECYCLE_STATE_PATH = Path(tmp) / "state.json"
            app_main._persist_lifecycle()

            # Simulate restart: fresh objects, then startup restore
            mgr.trades.clear()
            mgr.signal_to_trade_id.clear()
            app_main.desk.stabilizer = PortfolioStabilizer()
            app_main._load_lifecycle_state()
            self.assertIn("EQ-2", mgr.trades)
            self.assertEqual(mgr.trades["EQ-2"].status, "OPEN")
            self.assertEqual(app_main.desk.stabilizer.sector_notional.get("BANKING"), Decimal("300000.00"))


class UploadLimitTests(unittest.TestCase):
    def test_oversized_csv_is_rejected_before_any_write(self) -> None:
        import importlib

        with patch.dict(sys.modules, _stub_modules()):
            import main as app_main

            app_main = importlib.reload(app_main)
        big = types.SimpleNamespace(csv_content="x" * 2_100_000, source_tag="test")
        with self.assertRaises(Exception) as cm:
            app_main.upload_option_chain_csv_endpoint("NIFTY", big)
        self.assertEqual(cm.exception.status_code, 413)


def tearDownModule() -> None:
    """Leave sys.modules["main"] bound to the real app after the stubbed reloads above."""
    import importlib
    import sys

    if "main" in sys.modules:
        importlib.reload(sys.modules["main"])


if __name__ == "__main__":
    unittest.main()
