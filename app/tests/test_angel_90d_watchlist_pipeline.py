from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from angel_90d_watchlist_pipeline import generate_totp, run_watchlist_90d_pipeline
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")


def _mock_smartapi_candles() -> list[list]:
    rows: list[list] = []
    start = datetime(2026, 9, 10, 9, 15, tzinfo=IST)
    px = Decimal("2400.00")
    for day in range(65):
        d = start + timedelta(days=day)
        if d.weekday() >= 5:
            continue
        for bar in range(6):
            ts = d + timedelta(minutes=bar * 15)
            o = px
            c = px + (Decimal("5.00") if bar % 2 == 0 else Decimal("-1.50"))
            h = max(o, c) + Decimal("3.00")
            l = min(o, c) - Decimal("2.00")
            vol = 1200000 if bar == 2 else 300000
            rows.append([ts.isoformat(), float(o), float(h), float(l), float(c), vol])
            px = c
    return rows


SAMPLE_NEWS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>News</title>
<item><title>Reliance gains on strong energy demand</title></item>
</channel></rss>"""


class TestAngel90dWatchlistPipeline(unittest.TestCase):
    def test_totp_6_digits(self):
        code = generate_totp("JBSWY3DPEHPK3PXP", timestamp=1700000000.0)
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

    def test_end_to_end_pipeline_with_mocked_smartapi(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            scrip_rows = [{"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE"}]
            candles = _mock_smartapi_candles()
            sent: list[str] = []
            tg = TelegramPaperNotifier(bot_token="tok", chat_id="cid")

            def _fake_post(_url, _body, _headers):
                return {"status": True, "data": candles}

            with patch.object(tg, "send_markdown", side_effect=lambda m: sent.append(m) or True), patch(
                "news_stock_scanner._default_xml_fetcher", return_value=SAMPLE_NEWS
            ):
                rep = run_watchlist_90d_pipeline(
                    symbols=["RELIANCE"],
                    scrip_rows=scrip_rows,
                    api_key="key",
                    jwt_token="jwt",
                    out_dir=tmp,
                    notifier=tg,
                    notify_telegram=True,
                    min_90d_trades=0,
                    min_90d_win_rate=0.0,
                    min_90d_profit_factor=0.0,
                    http_post_json=_fake_post,
                )

            self.assertEqual(rep["data_source"], "REAL_ANGEL_ONE_HIST")
            self.assertIn("RELIANCE", rep["ratings_90d_by_symbol"])
            self.assertTrue((tmp / "RELIANCE_90d_real.csv").is_file())
            self.assertTrue((tmp / "combined_90d_watchlist_report.json").is_file())
            self.assertGreaterEqual(len(sent), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
