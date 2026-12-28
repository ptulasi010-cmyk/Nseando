from __future__ import annotations

import os
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_tg_all_secret_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_tg_all_admin_token_1234567890")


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

from band_screener import BandMover
from telegram_notifier import TelegramPaperNotifier
import main as app_main
from main import (
    get_bearish_3_to_6_screener,
    get_bullish_3_to_6_screener,
    scan_19_strategies_bar_endpoint,
    send_telegram_test_alert,
)


class TestTelegramAllAlertsV705(unittest.TestCase):
    def test_screener_strategy_and_test_ping_alerts(self):
        sent_messages: list[str] = []
        tg = TelegramPaperNotifier(bot_token="dummy_tok", chat_id="12345")
        with patch.object(tg, "send_markdown", side_effect=lambda txt: sent_messages.append(txt) or True):
            m_bull = BandMover(
                symbol="RELIANCE",
                direction="BULLISH_3_TO_6",
                ref_mode="prev_close",
                ref_price=Decimal("2485.00"),
                current_price=Decimal("2580.00"),
                pct_change=Decimal("3.82"),
                bar_volume=480000,
                session_volume=1250000,
                timestamp="2026-12-02T09:25:00+05:30",
            )
            self.assertTrue(tg.notify_band_screener_hits(direction="BULLISH +3% TO +6%", movers=[m_bull]))
            self.assertTrue(
                tg.notify_strategy_bar_hits(
                    symbol="RELIANCE",
                    sector="ENERGY",
                    triggered=[{"strategy_id": "KULLAMAGI_ORB", "bucket": "INTRADAY", "side": "BUY", "reason": "15m ORB breakout"}],
                )
            )

        self.assertEqual(len(sent_messages), 2)
        self.assertIn("BULLISH +3% TO +6% SCREENER", sent_messages[0])
        self.assertIn("RELIANCE", sent_messages[0])
        self.assertIn("19-STRATEGY SCAN", sent_messages[1])
        self.assertIn("KULLAMAGI_ORB", sent_messages[1])

        route_msgs: list[str] = []
        with patch.object(app_main.notifier, "send_markdown", side_effect=lambda txt: route_msgs.append(txt) or True):
            res = send_telegram_test_alert({"message": "Ping OK"}, _admin="ok")
            self.assertTrue(res["sent"])
            self.assertEqual(route_msgs[-1], "Ping OK")

            app_main.scanner.candles_by_symbol = {
                "RELIANCE": [
                    # Enough history for the 20-bar indicator window, with a +4% close on the
                    # last bar so the 3-6% band screener still has its move.
                    *[
                        {"ts": f"2026-12-02T{9 + (15 + i) // 60:02d}:{(15 + i) % 60:02d}:00+05:30",
                         "open": 2400.0 + i * 2, "high": 2404.0 + i * 2, "low": 2396.0 + i * 2,
                         "close": 2400.0 + i * 2, "volume": 300000 + i * 40000}
                        for i in range(29)
                    ],
                    # Volume must clear the 1.2x relative-volume gate the shared band rule
                    # applies (v7.1.7); 1.2M against a ~1.04M average was only 1.15x.
                    {"ts": "2026-12-02T11:45:00+05:30", "open": 2458.0, "high": 2560.0,
                     "low": 2455.0, "close": 2556.0, "volume": 2000000},
                ],
                "INFY": [
                    {"ts": "2026-12-01T15:15:00+05:30", "open": 1520.0, "high": 1525.0, "low": 1505.0, "close": 1510.0, "volume": 400000},
                    {"ts": "2026-12-02T09:20:00+05:30", "open": 1495.0, "high": 1500.0, "low": 1445.0, "close": 1450.0, "volume": 910000},
                ],
            }
            get_bullish_3_to_6_screener(notify=True)
            get_bearish_3_to_6_screener(notify=True)
            scan_19_strategies_bar_endpoint(
                {"symbol": "RELIANCE", "candles": app_main.scanner.candles_by_symbol["RELIANCE"], "notify_telegram": True},
                _admin="ok",
            )
        self.assertGreaterEqual(len(route_msgs), 4)


if __name__ == "__main__":
    unittest.main()
