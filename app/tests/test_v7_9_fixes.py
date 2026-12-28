from __future__ import annotations

import os
import re
import sys
import hmac
import hashlib
import json
import time
import types
import unittest
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = APP_DIR.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

os.environ.setdefault("PAPER_ADMIN_TOKEN", "test-admin-token-at-least-24-chars-long")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test-webhook-secret-12345")

from strategies_registry import STRATEGY_VERSION  # noqa: E402
from version import APP_VERSION  # noqa: E402


def _load_main_module():
    try:
        import main as main_mod
        return main_mod
    except ModuleNotFoundError:
        from tests.test_v7_4_app_wiring import _stub_modules
        stubs = _stub_modules()
        with patch.dict(sys.modules, stubs):
            if "main" in sys.modules:
                del sys.modules["main"]
            import main as main_mod
            return main_mod


class TestV709Fixes(unittest.IsolatedAsyncioTestCase):
    def test_health_endpoint_is_public_and_ok(self) -> None:
        main_mod = _load_main_module()
        self.assertIn("/health", main_mod.PUBLIC_PATHS)
        res = main_mod.health_check()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["mode"], "PAPER_ONLY")
        self.assertEqual(res["version"], APP_VERSION)

    def test_docker_healthcheck_uses_python_not_curl_and_dockerignore_exists(self) -> None:
        dockerfile = (APP_DIR / "Dockerfile").read_text(encoding="utf-8")
        compose = (APP_DIR / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertNotIn("curl", dockerfile)
        self.assertNotIn("curl", compose)
        self.assertIn("/health", dockerfile)
        self.assertIn("/health", compose)

        # v7.1.5 keeps a single canonical .dockerignore at the repository root; the app-level
        # copy is optional. Check whichever exists, and require at least one.
        candidates = [p for p in (REPO_DIR / ".dockerignore", APP_DIR / ".dockerignore") if p.exists()]
        self.assertTrue(candidates, "no .dockerignore in the repository")
        dockerignore = candidates[0].read_text(encoding="utf-8")
        for pat in (".env", "*.db", "data/", "__pycache__/"):
            self.assertIn(pat, dockerignore)

    def test_strategy_version_matches_changelog_and_readme(self) -> None:
        self.assertEqual(STRATEGY_VERSION, APP_VERSION)
        changelog = (APP_DIR / "CHANGELOG.md").read_text(encoding="utf-8")
        m = re.search(r"^##\s+(v\d+\.\d+\.\d+)", changelog, flags=re.MULTILINE)
        self.assertIsNotNone(m, "Top version header missing in CHANGELOG.md")
        self.assertEqual(STRATEGY_VERSION, m.group(1))

        readme = (REPO_DIR / "README.md").read_text(encoding="utf-8")
        self.assertIn(APP_VERSION, readme)

    async def test_scanner_run_now_returns_400_on_malformed_decimal_strings(self) -> None:
        main_mod = _load_main_module()
        secret = os.environ["PAPER_WEBHOOK_SECRET"]

        with self.assertRaises(main_mod.HTTPException) as ctx1:
            main_mod._parse_finite_decimal("not-a-number", "india_vix", min_val=Decimal("0"))
        self.assertEqual(ctx1.exception.status_code, 400)

        with self.assertRaises(main_mod.HTTPException) as ctx2:
            main_mod._parse_finite_decimal("NaN", "nifty_drawdown_pct", min_val=Decimal("0"))
        self.assertEqual(ctx2.exception.status_code, 400)

        payload = {"symbols": None, "india_vix": "not-a-number", "nifty_drawdown_pct": "0.20"}
        raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = hmac.new(secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256).hexdigest()

        class _Request:
            client = types.SimpleNamespace(host="127.0.0.1")
            async def body(self):
                return raw_body

        req1 = types.SimpleNamespace(**payload)
        with self.assertRaises(main_mod.HTTPException) as ctx3:
            await main_mod.run_smartapi_band_scan(
                req=req1, request=_Request(), x_webhook_secret=secret,
                x_webhook_signature=signature, x_webhook_timestamp=timestamp,
            )
        self.assertEqual(ctx3.exception.status_code, 400)

    def test_rotation_bridge_preserves_decimal_round_trip(self) -> None:
        @dataclass
        class _FakeSignal:
            symbol: str = "RELIANCE"
            sector: str = "ENERGY"
            side: str = "BUY"
            strategy_name: str = "SECTOR_ROTATION"
            entry_price: Decimal = Decimal("2945.35")
            stop_loss: Decimal = Decimal("2910.10")
            target_price: Decimal = Decimal("3015.85")
            confidence: int = 85
            reason: str = "Energy leadership"

        class _FakeSignalOrderReq:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        captured_reqs = []

        def _fake_submit(req, db=None):
            captured_reqs.append(req)
            return {"status": "ACCEPTED", "entry": str(req.entry_price)}

        fake_cfg = types.ModuleType("nse_desk.config")
        fake_cfg.get_settings = lambda: types.SimpleNamespace(tradingview_webhook_secret="test-secret-123456")

        fake_desk_main = types.ModuleType("nse_desk.desk_main")
        fake_desk_main.SignalOrderReq = _FakeSignalOrderReq
        fake_desk_main.record_paper_order = _fake_submit

        fake_sr = types.ModuleType("nse_desk.sector_rotation")
        fake_sr.NIFTY200_SECTORS = {"ENERGY": ["RELIANCE"]}
        fake_sr.SectorRotationDetector = lambda: types.SimpleNamespace(
            detect_movements=lambda **kw: [_FakeSignal()]
        )

        import nse_desk as _nse_desk_pkg
        prev_rb = sys.modules.pop("nse_desk.rotation_bridge", None)
        prev_attr = getattr(_nse_desk_pkg, "rotation_bridge", None)
        if hasattr(_nse_desk_pkg, "rotation_bridge"):
            delattr(_nse_desk_pkg, "rotation_bridge")
        try:
            with patch.dict(
                sys.modules,
                {
                    "nse_desk.config": fake_cfg,
                    "nse_desk.desk_main": fake_desk_main,
                    "nse_desk.sector_rotation": fake_sr,
                },
            ):
                from nse_desk import rotation_bridge
                out = rotation_bridge.run_sector_rotation_cycle(db=None, ohlcv_by_symbol={})
        finally:
            sys.modules.pop("nse_desk.rotation_bridge", None)
            if prev_rb is not None:
                sys.modules["nse_desk.rotation_bridge"] = prev_rb
            if prev_attr is not None:
                setattr(_nse_desk_pkg, "rotation_bridge", prev_attr)

        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["brent_crude_pct"], "0.0")
        self.assertEqual(len(captured_reqs), 1)
        req = captured_reqs[0]
        self.assertIsInstance(req.entry_price, Decimal)
        self.assertIsInstance(req.stop_loss, Decimal)
        self.assertIsInstance(req.target_price, Decimal)
        self.assertEqual(req.entry_price, Decimal("2945.35"))
        self.assertEqual(req.stop_loss, Decimal("2910.10"))
        self.assertEqual(req.target_price, Decimal("3015.85"))


if __name__ == "__main__":
    unittest.main()
