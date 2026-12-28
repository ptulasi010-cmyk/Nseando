from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from angel_one_adapter import AngelOneChainAdapter
from options_strategy_builder import build_strategy_preset, compute_chain_analytics, load_option_chain_csv


class AngelOneAdapterTests(unittest.TestCase):
    def test_scrip_master_filter_and_quote_normalization(self) -> None:
        fake_scrip_master = [
            {"name": "NIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "03DEC2026", "strike": "2450000.000000", "symbol": "NIFTY03DEC2624500CE"},
            {"name": "NIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "10DEC2026", "strike": "2450000.000000", "symbol": "NIFTY10DEC2624500CE"},
            {"name": "BANKNIFTY", "exch_seg": "NFO", "instrumenttype": "OPTIDX", "expiry": "03DEC2026", "strike": "5200000.000000", "symbol": "BANKNIFTY03DEC2652000CE"},
        ]
        adapter = AngelOneChainAdapter(http_get_json=lambda _url: fake_scrip_master)
        fetched = adapter.fetch_scrip_master()
        near_exp = adapter.select_expiry_contracts(fetched, underlying="NIFTY")
        self.assertEqual(len(near_exp), 1)
        self.assertEqual(near_exp[0]["expiry"], "03DEC2026")

        quotes = [
            {"strike": "24500", "option_type": "CE", "oi": 220000, "change_oi": 18000, "iv": "14.20", "bid": "124.00", "ask": "125.00"},
            {"strike": "24500", "option_type": "PE", "oi": 250000, "change_oi": 21000, "iv": "14.60", "bid": "118.00", "ask": "119.00"},
            {"strike": "24600", "option_type": "CE", "oi": 310000, "change_oi": 45000, "iv": "13.90", "bid": "76.00", "ask": "77.00"},
            {"strike": "24600", "option_type": "PE", "oi": 180000, "change_oi": -5000, "iv": "15.10", "bid": "165.00", "ask": "166.50"},
        ]
        rows = adapter.rows_from_market_quote_payload(quotes)
        self.assertEqual(len(rows), 2)
        analytics = compute_chain_analytics(rows)
        self.assertIn("pcr_oi", analytics)

        with tempfile.TemporaryDirectory() as tmpdir:
            csv_file = adapter.export_rows_to_csv(rows, Path(tmpdir) / "angel_nifty.csv")
            reloaded = load_option_chain_csv(csv_file)
            self.assertEqual(len(reloaded), 2)
            self.assertEqual(reloaded[0].strike, Decimal("24500"))
            legs = build_strategy_preset(
                preset="BULL_CALL_SPREAD",
                underlying="NIFTY",
                spot_price=Decimal("24500.00"),
                lots=1,
                chain_rows=reloaded,
            )
            self.assertEqual(legs[0].premium, Decimal("125.00"))
            self.assertEqual(legs[1].premium, Decimal("76.00"))



    def test_snapshot_save_and_chain_csv_upload_endpoint(self) -> None:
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

        sample_csv = """strike,ce_oi,ce_change_oi,ce_iv_pct,ce_bid,ce_ask,pe_bid,pe_ask,pe_iv_pct,pe_change_oi,pe_oi
24500,200000,15000,14.50,120.00,121.00,115.00,116.00,14.70,12000,220000
24600,250000,30000,14.10,75.00,76.00,160.00,161.50,15.00,-4000,170000
"""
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
            req = types.SimpleNamespace(csv_content=sample_csv, source_tag="ANGEL_ONE_EXPORT")
            resp = app_main.upload_option_chain_csv_endpoint("NIFTY", req)
            self.assertEqual(resp["status"], "CHAIN_CSV_LOADED")
            self.assertEqual(resp["rows_loaded"], 2)
            chain_resp = app_main.get_synthetic_option_chain("NIFTY", spot="24500.00")
            self.assertEqual(chain_resp["data_source"], "ANGEL_ONE_CHAIN_CSV")
            saved_file = Path(resp["saved_path"])
            if saved_file.exists():
                saved_file.unlink()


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
