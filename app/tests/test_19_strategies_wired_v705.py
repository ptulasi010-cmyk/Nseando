from __future__ import annotations

import os
import sys
import types
import unittest

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_wire_19_secret_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_wire_19_admin_token_1234567890")


def _ensure_fastapi_stub() -> None:
    # Use the real packages whenever they are installed. The previous guard only checked
    # sys.modules, so whichever module was imported first installed a permanent fake
    # pydantic and broke every later import of nse_desk.config.
    try:
        import fastapi  # noqa: F401
        import fastapi.responses  # noqa: F401
        import pydantic  # noqa: F401
        return
    except ImportError:
        pass
    if "fastapi" in sys.modules:
        return
    fake_fastapi = types.ModuleType("fastapi")
    fake_fastapi.BackgroundTasks = object
    fake_fastapi.FastAPI = lambda *a, **kw: types.SimpleNamespace(
        get=lambda *x, **y: (lambda f: f), post=lambda *x, **y: (lambda f: f)
    )
    fake_fastapi.Header = lambda **kw: None
    fake_fastapi.Depends = lambda *a, **kw: None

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
    sys.modules["fastapi"] = fake_fastapi
    sys.modules["fastapi.responses"] = fake_responses

    if "pydantic" not in sys.modules:
        fake_pydantic = types.ModuleType("pydantic")

        class _BaseModel:
            def __init__(self, **kw):
                for k, v in kw.items():
                    setattr(self, k, v)

        fake_pydantic.BaseModel = _BaseModel
        fake_pydantic.Field = lambda default=None, **kw: default
        sys.modules["pydantic"] = fake_pydantic


_ensure_fastapi_stub()

from strategies import ALL_STRATEGY_CLASSES
from strategies_registry import (
    STRATEGY_REGISTRY,
    get_strategy_source_code,
)
from main import get_strategy_code_endpoint, scan_19_strategies_bar_endpoint


class Test19StrategiesWiredV705(unittest.TestCase):
    def test_all_registered_classes_wired_with_module_paths_and_source(self):
        self.assertEqual(len(ALL_STRATEGY_CLASSES), 22)
        self.assertEqual(len(STRATEGY_REGISTRY), 22)
        for cls in ALL_STRATEGY_CLASSES:
            inst = cls()
            sdef = STRATEGY_REGISTRY[inst.strategy_id]
            # Library strategies are registered through an adapter closure, so identity
            # with the class method is not the contract; the module path is.
            self.assertTrue(callable(sdef.evaluator))
            self.assertTrue(sdef.module_path.endswith(cls.__name__))
            self.assertTrue(sdef.module_path.startswith("strategies."))
            src = get_strategy_source_code(inst.strategy_id)
            self.assertIn(f"class {cls.__name__}", src)
            resp = get_strategy_code_endpoint(inst.strategy_id, _admin="ok")
            self.assertEqual(resp["strategy_id"], inst.strategy_id)
            self.assertIn("def evaluate(", resp["source_code"])

    def test_scan_19_strategies_bar_endpoint(self):
        # Enough history for the indicator set: the library needs a 20-bar dispersion window.
        candles = []
        price = 2400.0
        for i in range(30):
            ts = f"2026-12-02T09:{15 + i:02d}:00+05:30" if i < 45 else ""
            ts = f"2026-12-02T{9 + (15 + i) // 60:02d}:{(15 + i) % 60:02d}:00+05:30"
            price += 5.0
            candles.append({
                "ts": ts, "open": price - 3.0, "high": price + 4.0, "low": price - 5.0,
                "close": price, "volume": 300000 + i * 40000,
            })
        res = scan_19_strategies_bar_endpoint({"symbol": "RELIANCE", "candles": candles}, _admin="ok")
        self.assertEqual(res["symbol"], "RELIANCE")
        self.assertGreaterEqual(res["triggered_count"], 1)
        for item in res["triggered"]:
            self.assertTrue(item["module"].startswith("strategies."))


if __name__ == "__main__":
    unittest.main()
