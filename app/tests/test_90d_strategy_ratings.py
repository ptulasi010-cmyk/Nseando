from __future__ import annotations

import os
import sys
import types
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_90d_eval_secret_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_90d_eval_admin_token_1234567890")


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

from backtest_engine import OhlcvBar
from strategy_90d_evaluator import evaluate_90d_strategy_leaderboard
from telegram_notifier import TelegramPaperNotifier
from main import evaluate_90d_strategy_ratings_endpoint

IST = ZoneInfo("Asia/Kolkata")


def _sample_90d_bars() -> list[OhlcvBar]:
    bars: list[OhlcvBar] = []
    start = datetime(2026, 9, 3, 9, 15, tzinfo=IST)
    px = Decimal("2400.00")
    for day in range(75):
        day_base = start + timedelta(days=day)
        if day_base.weekday() >= 5:
            continue
        for idx in range(6):
            ts = day_base + timedelta(minutes=idx * 15)
            o = px
            c = px + (Decimal("5.00") if idx % 2 == 0 else Decimal("-1.50"))
            h = max(o, c) + Decimal("3.00")
            l = min(o, c) - Decimal("2.50")
            vol = 1200000 if idx == 2 else 300000
            bars.append(
                OhlcvBar(
                    ts=ts,
                    open=o,
                    high=h,
                    low=l,
                    close=c,
                    volume=vol,
                    data_source="NON_REAL_SYNTHETIC",
                )
            )
            px = c
    return bars


class Test90DayStrategyRatings(unittest.TestCase):
    def test_leaderboard_identifies_winner_and_90d_conditions(self):
        sent: list[str] = []
        tg = TelegramPaperNotifier(bot_token="tok", chat_id="cid")
        with patch.object(tg, "send_markdown", side_effect=lambda m: sent.append(m) or True):
            out = evaluate_90d_strategy_leaderboard(
                symbol="RELIANCE",
                bars=_sample_90d_bars(),
                strategy_ids=["KULLAMAGI_ORB", "AZIZ_VWAP_RECLAIM", "EMA_9_20_CROSS_SWING_V1"],
                notifier=tg,
                notify_telegram=True,
            )

        self.assertIsNotNone(out["highest_winning_strategy"])
        self.assertEqual(len(out["strategies"]), 3)
        top = out["highest_winning_strategy"]
        self.assertIn("Day 1→Day 90 Winning Condition", top["winning_condition_1_to_90d"])
        self.assertIn("Day 1→Day 90 Losing Condition", top["losing_condition_1_to_90d"])
        self.assertEqual(len(top["phase_breakdown"]), 3)
        self.assertTrue(out["telegram_sent"])
        self.assertEqual(len(sent), 1)

    def test_endpoint_wiring(self):
        bars_payload = [
            {
                "timestamp": b.ts.isoformat(),
                "open": str(b.open),
                "high": str(b.high),
                "low": str(b.low),
                "close": str(b.close),
                "volume": b.volume,
                "data_source": b.data_source,
            }
            for b in _sample_90d_bars()[:40]
        ]
        res = evaluate_90d_strategy_ratings_endpoint(
            {"symbol": "RELIANCE", "bars": bars_payload, "strategy_ids": ["KULLAMAGI_ORB"]},
            _admin="ok",
        )
        self.assertEqual(res["symbol"], "RELIANCE")
        self.assertEqual(len(res["strategies"]), 1)


if __name__ == "__main__":
    unittest.main()
