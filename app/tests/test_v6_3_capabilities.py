from __future__ import annotations

import hashlib
import unittest
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from lifecycle_and_indicators import (
    TradeLifecycleManager,
    compute_plus_minus_di_adx,
    validate_realistic_execution,
)
from nifty200_universe import (
    NIFTY_200_SYMBOLS,
    build_nifty200_token_map,
    classify_nifty200_sector,
)
from risk_engine import PortfolioStabilizer
from smartwebsocket_v2_feed import SmartWebSocketV2Auth, SmartWebSocketV2ReadOnlyFeed

IST = ZoneInfo("Asia/Kolkata")


class _FakeStabilizer(PortfolioStabilizer):
    pass


class _FakeDesk:
    def __init__(self) -> None:
        self.stabilizer = _FakeStabilizer()


class V63CapabilitiesTests(unittest.TestCase):
    def test_nifty200_universe_has_200_unique_symbols_and_sectors(self) -> None:
        self.assertEqual(len(NIFTY_200_SYMBOLS), 200)
        self.assertEqual(len(set(NIFTY_200_SYMBOLS)), 200)
        # Test fixture master only: tokens here are labelled fixtures, not real Angel One tokens.
        fixture_master = [
            {"token": str(90000 + i), "symbol": f"{sym}-EQ", "name": sym, "exch_seg": "NSE"}
            for i, sym in enumerate(NIFTY_200_SYMBOLS)
        ]
        tokens = build_nifty200_token_map(fixture_master)
        self.assertEqual(len(tokens), 200)
        self.assertEqual(classify_nifty200_sector("RELIANCE"), "ENERGY")
        self.assertEqual(classify_nifty200_sector("HDFCBANK"), "BANKING")

    def test_plus_minus_di_and_adx_wilder_calculation(self) -> None:
        highs = [Decimal(str(100 + i * 2)) for i in range(25)]
        lows = [Decimal(str(98 + i * 2)) for i in range(25)]
        closes = [Decimal(str(99 + i * 2)) for i in range(25)]
        reading = compute_plus_minus_di_adx(highs, lows, closes, period=14)
        self.assertGreater(reading.plus_di, reading.minus_di)
        self.assertGreater(reading.adx, Decimal("0.00"))

    def test_smartwebsocket_v2_auth_packet_and_bar_builder(self) -> None:
        auth = SmartWebSocketV2Auth(
            api_key="k1",
            client_code="C123",
            feed_token="ftok",
            jwt_token="jtok",
            read_only=True,
        )
        feed = SmartWebSocketV2ReadOnlyFeed(auth=auth, token_to_symbol={"10001": "RELIANCE"})
        self.assertTrue(feed.connect())
        feed.subscribe_tokens(["10001"], mode=2)
        t1 = feed.ingest_packet(
            {
                "token": "10001",
                "last_traded_price": "1340.00",
                "volume": 12000,
                "timestamp_ist": "2026-12-02T09:35:00+05:30",
            }
        )
        t2 = feed.ingest_packet(
            {
                "token": "10001",
                "last_traded_price": "1355.00",
                "volume": 25000,
                "timestamp_ist": "2026-12-02T09:36:00+05:30",
            }
        )
        self.assertIsNotNone(t1)
        self.assertIsNotNone(t2)
        # 1-minute candles: the 09:35 tick closes at the 09:36 boundary
        closed = feed.get_closed_bars("RELIANCE")
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].open, Decimal("1340.00"))
        self.assertEqual(closed[0].close, Decimal("1340.00"))
        bar = feed.get_bar("RELIANCE")
        self.assertIsNotNone(bar)
        assert bar is not None
        self.assertEqual(bar.open_price, Decimal("1355.00"))
        self.assertEqual(bar.close_price, Decimal("1355.00"))
        self.assertEqual(bar.tick_count, 1)  # each tick is in its own 1-minute candle
        self.assertEqual(closed[0].tick_count, 1)
        feed.disconnect()
        self.assertFalse(feed.connected)

    def test_trade_lifecycle_sector_release_restart_recovery_and_execution_validation(self) -> None:
        exec_chk = validate_realistic_execution(
            timestamp_ist=datetime(2026, 12, 2, 10, 15, tzinfo=IST),
            side="BUY",
            entry_price=Decimal("1000.00"),
            stop_price=Decimal("980.00"),
            target_price=Decimal("1060.00"),
            ask_price=Decimal("1001.00"),
            slippage_bps=Decimal("10.0"),
            min_rr=Decimal("2.0"),
        )
        self.assertTrue(exec_chk.valid)

        after_hours = validate_realistic_execution(
            timestamp_ist=datetime(2026, 12, 2, 16, 0, tzinfo=IST),
            side="BUY",
            entry_price=Decimal("1000.00"),
            stop_price=Decimal("980.00"),
            target_price=Decimal("1060.00"),
        )
        self.assertFalse(after_hours.valid)
        self.assertEqual(after_hours.reason, "OUTSIDE_NSE_MARKET_HOURS")

        desk = _FakeDesk()
        desk.stabilizer._sector_notional["ENERGY"] = Decimal("1500000.00")
        mgr = TradeLifecycleManager(desk=desk)
        sig = hashlib.sha256(b"2026-12-02:KULLAMAGI_ORB:RELIANCE:BUY").hexdigest()
        tr = mgr.open_trade(
            trade_id="TRD-001",
            signal_id=sig,
            symbol="RELIANCE",
            sector="ENERGY",
            bucket="INTRADAY",
            strategy_id="KULLAMAGI_ORB",
            side="BUY",
            entry_price=Decimal("1000.00"),
            stop_price=Decimal("980.00"),
            target_price=Decimal("1080.00"),
            quantity=500,
            entry_timestamp=datetime(2026, 12, 2, 9, 45, tzinfo=IST),
        )
        self.assertEqual(tr.status, "OPEN")
        mgr.transition_trade(
            trade_id="TRD-001",
            new_status="PARTIAL_EXIT",
            exit_price=Decimal("1040.00"),
            exit_timestamp=datetime(2026, 12, 2, 10, 30, tzinfo=IST),
            exit_reason="RR2_PARTIAL",
            close_quantity=250,
            gross_pnl_inr=Decimal("10000.00"),
            net_pnl_inr=Decimal("9850.00"),
        )
        self.assertEqual(tr.remaining_quantity, 250)
        self.assertEqual(desk.stabilizer._sector_notional["ENERGY"], Decimal("1250000.00"))

        # Simulate restart into a fresh manager
        snap_json = mgr.export_state_json()
        mgr2 = TradeLifecycleManager(desk=desk)
        count = mgr2.recover_from_state_json(snap_json)
        self.assertEqual(count, 1)
        self.assertEqual(mgr2.trades["TRD-001"].remaining_quantity, 250)


if __name__ == "__main__":
    unittest.main()
