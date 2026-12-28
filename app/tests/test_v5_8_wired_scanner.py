from __future__ import annotations

import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from smart_paper_desk import SmartPaperDesk
from smartapi_scanner import Nifty200ScanConfig, SmartApiNifty200Scanner
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")


def _build_series(start_px: float, end_px: float, bars: int = 26) -> list[list]:
    rows = [["2026-11-30 15:25:00+05:30", start_px, start_px, start_px, start_px, 100000]]
    base = datetime(2026, 12, 1, 9, 15, tzinfo=IST)
    step = (end_px - start_px) / (bars - 1)
    for i in range(bars):
        px = round(start_px + step * i, 2)
        # The shared band rule (v7.1.7) needs relative volume >= 1.2, so the closing bar of a
        # real mover carries the volume; constant volume would fail the gate.
        vol = 40000 if i < bars - 1 else 120000
        rows.append(
            [
                (base + timedelta(minutes=5 * i)).isoformat(),
                px,
                round(px + 2.0, 2),
                round(px - 2.0, 2),
                px,
                vol,
            ]
        )
    return rows


class FakeSmartApiClient:
    def __init__(self) -> None:
        self.series = {
            "1594": _build_series(1000.0, 1045.0),  # INFY +4.50% bullish
            "3456": _build_series(1000.0, 955.0),   # TATAMOTORS -4.50% bearish
            "1660": _build_series(1000.0, 1005.0),  # ITC +0.50% outside 3-6% band
        }

    def getCandleData(self, payload: dict) -> dict:
        return {"status": True, "data": self.series.get(payload["symboltoken"], [])}


class TestV58WiredScanner(unittest.TestCase):
    def setUp(self) -> None:
        self.seen_keys: set[str] = set()
        self.persisted_rows: list[dict] = []
        self.desk = SmartPaperDesk()

        def is_dup(key: str) -> bool:
            return key in self.seen_keys

        def persist(**kw) -> None:
            self.seen_keys.add(kw["dedupe_key"])
            self.persisted_rows.append(kw)

        self.scanner = SmartApiNifty200Scanner(
            smart_client=FakeSmartApiClient(),
            config=Nifty200ScanConfig(
                symbols=("INFY", "TATAMOTORS", "ITC"),
                token_map={"INFY": "1594", "TATAMOTORS": "3456", "ITC": "1660"},
                min_request_gap_sec=0.0,
                min_session_volume=100_000,
                paper_mode=True,
            ),
            desk=self.desk,
            notifier=TelegramPaperNotifier(bot_token="", chat_id=""),
            is_duplicate_fn=is_dup,
            persist_trade_fn=persist,
        )

    def test_end_to_end_scanner_to_desk_and_persistence(self) -> None:
        res = self.scanner.scan_universe()
        self.assertEqual(res["scanned_symbols"], 3)
        self.assertEqual(res["bullish_count"], 1)
        self.assertEqual(res["bearish_count"], 1)
        self.assertGreater(res["signals_matched"], 0)
        self.assertGreater(res["plans_executed"], 0)
        self.assertEqual(len(self.persisted_rows), res["plans_executed"])

        self.assertEqual([m.symbol for m in self.scanner.latest_movers["bullish"]], ["INFY"])
        self.assertEqual([m.symbol for m in self.scanner.latest_movers["bearish"]], ["TATAMOTORS"])

        # Second scan on same day must deduplicate
        res2 = self.scanner.scan_universe()
        self.assertEqual(res2["plans_executed"], 0)


if __name__ == "__main__":
    unittest.main()
