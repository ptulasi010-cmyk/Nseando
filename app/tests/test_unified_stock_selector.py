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
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_unified_secret_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_unified_admin_token_1234567890")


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

from news_stock_scanner import GlobalLocalNewsStockScanner
from telegram_notifier import TelegramPaperNotifier
from unified_stock_selector import UnifiedStockSelector
from main import unified_stock_selection_endpoint

IST = ZoneInfo("Asia/Kolkata")


def _make_90d_bullish_breakout_candles() -> list[dict]:
    """Generate multi-day intraday bars ending with a +3.8% ORB + VWAP + high-RVOL breakout."""
    candles: list[dict] = []
    base_day = datetime(2026, 10, 15, 9, 15, tzinfo=IST)
    price = Decimal("2400.00")
    # 12 historical trading days inside 90-day window
    for d in range(12):
        day_dt = base_day + timedelta(days=d * 3)
        for b in range(8):
            ts = day_dt + timedelta(minutes=b * 15)
            o = price
            c = price + (Decimal("6.00") if b % 2 == 0 else Decimal("-2.00"))
            h = max(o, c) + Decimal("4.00")
            l = min(o, c) - Decimal("3.00")
            candles.append(
                {
                    "ts": ts.isoformat(),
                    "open": str(o),
                    "high": str(h),
                    "low": str(l),
                    "close": str(c),
                    "volume": 300000,
                }
            )
            price = c

    # Current session: prev close is `price` (~2496), surge +3.85% on high RVOL after 09:30 IST
    today = datetime(2026, 12, 2, 9, 15, tzinfo=IST)
    sess = [
        (today, price + Decimal("15"), price + Decimal("35"), price + Decimal("10"), price + Decimal("30"), 400000),
        (today + timedelta(minutes=15), price + Decimal("30"), price + Decimal("65"), price + Decimal("28"), price + Decimal("60"), 550000),
        (today + timedelta(minutes=30), price + Decimal("60"), price + Decimal("102"), price + Decimal("58"), price + Decimal("96"), 1400000),
    ]
    for ts, o, h, l, c, vol in sess:
        candles.append(
            {
                "ts": ts.isoformat(),
                "open": str(o),
                "high": str(h),
                "low": str(l),
                "close": str(c),
                "volume": vol,
            }
        )
    return candles


SAMPLE_NEWS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Market</title>
<item><title>Reliance surges on major energy order win and strong refining margins</title></item>
</channel></rss>"""


class TestUnifiedStockSelector(unittest.TestCase):
    def test_select_meets_19_strategies_all_screeners_news_and_90d(self):
        sent: list[str] = []
        tg = TelegramPaperNotifier(bot_token="tok", chat_id="cid")
        news = GlobalLocalNewsStockScanner(
            global_feeds=["https://example.com/g"],
            local_feeds=["https://example.com/l"],
            fetcher=lambda _u: SAMPLE_NEWS,
            notifier=tg,
        )
        selector = UnifiedStockSelector(news_scanner=news, notifier=tg)
        candles_map = {"RELIANCE": _make_90d_bullish_breakout_candles()}

        with patch.object(tg, "send_markdown", side_effect=lambda m: sent.append(m) or True):
            res = selector.select_stocks(
                candles_by_symbol=candles_map,
                require_news=True,
                require_band_screener=True,
                require_alpha_gate=True,
                notify_telegram=True,
            )

        self.assertEqual(res["selected_count"], 1)
        self.assertTrue(res["telegram_sent"])
        pick = res["selected_stocks"][0]
        self.assertEqual(pick["symbol"], "RELIANCE")
        self.assertGreaterEqual(pick["matched_19_strategies_count"], 1)
        self.assertIsNotNone(pick["band_screener"])
        self.assertTrue(pick["alpha_gate"]["allow_trade"])
        self.assertGreaterEqual(len(pick["news_hits"]), 1)
        self.assertIn("bars", pick["backtest_90d"])
        self.assertIn("net_pnl_inr", pick["backtest_90d"])

    def test_endpoint_wiring(self):
        with patch("news_stock_scanner._default_xml_fetcher", return_value=SAMPLE_NEWS):
            res = unified_stock_selection_endpoint(
                {
                    "candles_by_symbol": {"RELIANCE": _make_90d_bullish_breakout_candles()},
                    "require_band_screener": True,
                    "notify_telegram": False,
                },
                _admin="ok",
            )
        self.assertEqual(res["mode"], "PAPER_ONLY")
        self.assertEqual(res["selected_count"], 1)


if __name__ == "__main__":
    unittest.main()
