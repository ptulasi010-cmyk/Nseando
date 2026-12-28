from __future__ import annotations

import os
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

from scan_validation import (
    MAX_SCAN_CANDLES, validate_breadth, validate_scan_candles, validate_symbol,
)

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_scan_validation_secret_987")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_scan_validation_admin_token_123456")


def _candle(i: int, **over) -> dict:
    base = {"ts": f"2026-12-02T09:{15 + i:02d}:00+05:30", "open": "100.00", "high": "101.00",
            "low": "99.50", "close": "100.50", "volume": 1000}
    base.update(over)
    return base


class ScanCandleValidationTests(unittest.TestCase):
    def test_valid_candles_pass_through(self) -> None:
        cs = [_candle(i) for i in range(5)]
        self.assertEqual(validate_scan_candles(cs), cs)

    def test_empty_missing_and_non_list_rejected(self) -> None:
        for bad in (None, [], "candles", {"a": 1}):
            with self.assertRaises(ValueError):
                validate_scan_candles(bad)

    def test_too_many_candles_rejected(self) -> None:
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(i % 300) for i in range(MAX_SCAN_CANDLES + 1)])

    def test_non_numeric_nan_inf_zero_and_negative_prices_rejected(self) -> None:
        for field, value in (("open", "abc"), ("high", "NaN"), ("low", "Infinity"),
                             ("close", 0), ("open", -5), ("high", True), ("low", None)):
            with self.subTest(field=field, value=value):
                with self.assertRaises(ValueError):
                    validate_scan_candles([_candle(0, **{field: value})])

    def test_inconsistent_ohlc_rejected(self) -> None:
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, high="99.00")])  # high below open/close
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, low="102.00")])  # low above open/close

    def test_timestamp_rules(self) -> None:
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, ts="2026-12-02T09:15:00")])  # no offset
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, ts="not a time")])
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(1), _candle(0)])  # out of order
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0), _candle(0)])  # duplicate

    def test_volume_rules(self) -> None:
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, volume=-1)])
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, volume="many")])
        with self.assertRaises(ValueError):
            validate_scan_candles([_candle(0, volume=1.5)])
        validate_scan_candles([_candle(0, volume="250")])  # numeric string is allowed

    def test_candle_must_be_object(self) -> None:
        with self.assertRaises(ValueError):
            validate_scan_candles([["2026-12-02T09:15:00+05:30", 1, 1, 1, 1, 1]])


class ScalarValidationTests(unittest.TestCase):
    def test_symbol(self) -> None:
        self.assertEqual(validate_symbol(" reliance "), "RELIANCE")
        self.assertEqual(validate_symbol("M&M"), "M&M")
        for bad in ("", "A" * 21, "REL IANCE", "../etc", "<script>", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_symbol(bad)

    def test_breadth_range(self) -> None:
        self.assertEqual(validate_breadth("1.50"), Decimal("1.50"))
        for bad in ("0", "0.05", "11", "nan", True, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_breadth(bad)


class ScanEndpointTests(unittest.TestCase):
    def _endpoint(self):
        import importlib

        fake = types.ModuleType("fastapi")

        class _HTTPExc(Exception):
            def __init__(self, status_code=400, detail=""):
                self.status_code = status_code
                self.detail = detail

        fake.BackgroundTasks = object
        fake.FastAPI = lambda *a, **kw: types.SimpleNamespace(
            get=lambda *x, **y: (lambda f: f),
            post=lambda *x, **y: (lambda f: f),
            add_middleware=lambda *x, **y: None,
        )
        fake.Header = lambda **kw: None
        fake.Depends = lambda *a, **kw: None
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
            import main as app_main

            return importlib.reload(app_main)

    def test_endpoint_rejects_bad_input_with_400(self) -> None:
        app_main = self._endpoint()
        bad_payloads = [
            {"candles": []},
            {"candles": [_candle(0, high="50")]},
            {"candles": [_candle(0)], "symbol": "A B"},
            {"candles": [_candle(0)], "breadth_adv_dec_ratio": "nan"},
            {"candles": [_candle(i) for i in range(MAX_SCAN_CANDLES + 1)]},
        ]
        for payload in bad_payloads:
            with self.subTest(keys=sorted(payload)):
                with self.assertRaises(Exception) as cm:
                    app_main.scan_19_strategies_bar_endpoint(payload, None)
                self.assertEqual(cm.exception.status_code, 400)
                self.assertTrue(cm.exception.detail.startswith("INVALID_SCAN_INPUT"))

    def test_endpoint_accepts_valid_input(self) -> None:
        app_main = self._endpoint()
        out = app_main.scan_19_strategies_bar_endpoint({"symbol": "RELIANCE", "candles": [_candle(i) for i in range(30)]}, None)
        self.assertEqual(out["symbol"], "RELIANCE")
        self.assertIn("triggered_count", out)


if __name__ == "__main__":
    unittest.main()
