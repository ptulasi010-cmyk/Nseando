from __future__ import annotations

import os
import sys
import types
import unittest
from decimal import Decimal
from unittest.mock import patch

os.environ.setdefault("PAPER_ONLY", "true")
os.environ.setdefault("PAPER_WEBHOOK_SECRET", "test_news_tg_secret_987654")
os.environ.setdefault("PAPER_ADMIN_TOKEN", "test_news_tg_admin_token_1234567890")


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
from main import scan_global_local_news_stock_picks


SAMPLE_GLOBAL_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Global</title>
<item><title>Crude oil jumps on OPEC supply cut; US tech AI deals surge</title><link>https://example.com/g1</link></item>
<item><title>Local weather forecast remains mild across regions</title><link>https://example.com/g2</link></item>
</channel></rss>"""

SAMPLE_LOCAL_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Local</title>
<item><title>Reliance wins major energy contract; Infosys beats street estimates</title><link>https://example.com/l1</link></item>
<item><title>HDFC Bank reports strong credit growth as RBI holds repo rate</title><link>https://example.com/l2</link></item>
</channel></rss>"""


class TestGlobalLocalNewsStockPicks(unittest.TestCase):
    def test_scan_picks_stocks_and_sends_telegram_alert(self):
        sent: list[str] = []
        tg = TelegramPaperNotifier(bot_token="tok", chat_id="cid")

        def _fake_fetch(url: str) -> str:
            return SAMPLE_GLOBAL_RSS if "yahoo" in url else SAMPLE_LOCAL_RSS

        with patch.object(tg, "send_markdown", side_effect=lambda msg: sent.append(msg) or True):
            scanner = GlobalLocalNewsStockScanner(
                global_feeds=["https://feeds.finance.yahoo.com/test"],
                local_feeds=["https://www.moneycontrol.com/test"],
                fetcher=_fake_fetch,
                notifier=tg,
            )
            out = scanner.scan_and_notify(min_score=Decimal("10.00"), limit=10)

        self.assertEqual(out["global_headlines"], 2)
        self.assertEqual(out["local_headlines"], 2)
        self.assertGreaterEqual(out["stock_picks_count"], 3)
        self.assertTrue(out["telegram_sent"])
        self.assertEqual(len(sent), 1)
        self.assertIn("RELIANCE", sent[0])
        self.assertIn("INFY", sent[0])

    def test_endpoint_wiring(self):
        with patch("news_stock_scanner._default_xml_fetcher", side_effect=lambda url: SAMPLE_LOCAL_RSS if "moneycontrol" in url else SAMPLE_GLOBAL_RSS):
            res = scan_global_local_news_stock_picks({"min_score": "10.00", "notify_telegram": False}, _admin="ok")
        self.assertEqual(res["mode"], "PAPER_ONLY")
        self.assertGreaterEqual(res["stock_picks_count"], 1)


if __name__ == "__main__":
    unittest.main()
