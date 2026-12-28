from __future__ import annotations

import os
import tempfile
import unittest
import uuid
from decimal import Decimal

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_webhook_secret_key_min_12_chars")
# The exit route is admin-protected; without this the app answers 503 ADMIN_TOKEN_NOT_CONFIGURED.
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_admin_token_0123456789abcdef")
# Keep the lifecycle JSON store out of the working tree.
_TMP_DIR = tempfile.mkdtemp(prefix="node709_exit_test_")
os.environ.setdefault("LIFECYCLE_STATE_PATH", os.path.join(_TMP_DIR, "lifecycle_state.json"))
os.environ.setdefault("ULTIMATE_DB_PATH", os.path.join(_TMP_DIR, "node709_ultimate.db"))

try:
    from fastapi.testclient import TestClient
    import main as app_main

    FASTAPI_AVAILABLE = True
except ImportError:
    FASTAPI_AVAILABLE = False


def _reload_main():
    """Rebuild main from source.

    Other test modules import main under stubbed fastapi/pydantic; whichever of them runs
    last can leave a fake app object in sys.modules. Reloading here guarantees this module
    gets the real FastAPI app regardless of test order.
    """
    import importlib
    import main as _m

    return importlib.reload(_m)


class EquityExitKillSwitchTests(unittest.TestCase):
    def test_equity_exit_route_triggers_kill_switch_after_consecutive_losses(self) -> None:
        if not FASTAPI_AVAILABLE:
            # Fallback direct invocation if FastAPI is absent in host environment
            from datetime import datetime
            from zoneinfo import ZoneInfo
            from equity_exit_hook import close_equity_position
            from risk_engine import PortfolioStabilizer

            stab = PortfolioStabilizer()
            for i in range(1, 5):
                out = close_equity_position(
                    trade_id=f"EQ-LOSS-{i}",
                    symbol="RELIANCE",
                    strategy_id="KULLAMAGI_ORB",
                    side="BUY",
                    quantity=100,
                    entry_price=Decimal("1320.00"),
                    exit_price=Decimal("1300.00"),
                    exit_reason="STOP_LOSS",
                    exit_timestamp=datetime(2026, 12, 2, 11, i, tzinfo=ZoneInfo("Asia/Kolkata")),
                    stabilizer=stab,
                )
            self.assertTrue(out["kill_switch_triggered"])
            return

        global app_main
        app_main = _reload_main()
        app_main.desk = app_main.SmartPaperDesk()
        client = TestClient(app_main.app)
        # Unique per run: the desk may share a database file between runs.
        run = uuid.uuid4().hex[:6]
        self.assertFalse(app_main.desk.stabilizer.kill_switch_triggered)

        # Record 4 consecutive equity stop-loss exits via POST /api/v5/paper-trades/equity/exit
        for i in range(1, 5):
            resp = client.post(
                "/api/v5/paper-trades/equity/exit",
                headers={"X-Admin-Token": os.environ["PAPER_ADMIN_TOKEN"]},
                json={
                    "trade_id": f"EQ-API-LOSS-{run}-{i}",
                    "symbol": "RELIANCE",
                    "strategy_id": "KULLAMAGI_ORB",
                    "segment": "EQUITY_INTRADAY",
                    "side": "BUY",
                    "quantity": 100,
                    "entry_price": "1320.00",
                    "exit_price": "1300.00",
                    "exit_reason": "STOP_LOSS",
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            data = resp.json()
            self.assertEqual(data["consecutive_losses"], i)

        self.assertTrue(data["kill_switch_triggered"])
        self.assertTrue(app_main.desk.stabilizer.kill_switch_triggered)


if __name__ == "__main__":
    unittest.main()
