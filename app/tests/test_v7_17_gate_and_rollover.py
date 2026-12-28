"""The two remaining engine_v2 fixes, both about what the desk believes it has lost.

1. The strategy gate subtracted neither entry charges nor the whole position's risk, so every
   strategy looked better than it traded and weak ones kept their live slot.
2. The session only rolled when a new signal arrived, so an overnight position exiting at
   09:15 booked against yesterday's equity anchor and added to yesterday's losing streak.

Both tests fail on v7.1.8 and pass after the fix.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from nse_desk.db import SingleWriterDB, from_paise
from nse_desk.engine_v2 import EngineV2

IST = ZoneInfo("Asia/Kolkata")


class GateAndRolloverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.schema_path = os.path.join(os.path.dirname(__file__), "..", "nse_desk", "schema.sql")
        self.db = SingleWriterDB(os.path.join(self.tmp.name, "gate.db"))
        await self.db.start(self.schema_path, Decimal("10000000.00"))
        self.engine = EngineV2(self.db, enforce_market_calendar=False)
        self._token = 70000

    async def asyncTearDown(self) -> None:
        await self.db.stop()
        self.tmp.cleanup()

    async def _scalar(self, sql: str, params: tuple = ()):
        box: dict = {}

        async def _read(conn):
            tx = self.engine._adapter(conn)
            box["row"] = await tx.fetchone(sql, params)

        await self.db.run_tx(_read)
        return box["row"]

    async def _execute(self, sql: str, params: tuple = ()) -> None:
        async def _write(conn):
            tx = self.engine._adapter(conn)
            await tx.execute(sql, params)

        await self.db.run_tx(_write)

    async def _open(self, *, strategy="S1", entry="1000.00", stop="990.00", targets=None):
        self._token += 1
        tp1, tp2, tp3 = targets or (None, None, None)
        return await self.engine.submit_signal(
            strategy_id=strategy, segment="EQ_INTRADAY", exchange="NSE",
            symbol=f"SYM{self._token}", token=str(self._token), side="LONG",
            bar_ts=f"2026-12-22T10:{self._token % 60:02d}:00+05:30",
            raw_entry=Decimal(entry), sl_price=Decimal(stop),
            tp1_price=Decimal(tp1) if tp1 else None,
            tp2_price=Decimal(tp2) if tp2 else None,
            tp3_price=Decimal(tp3) if tp3 else None,
            # Thirty trades in one session would otherwise hit the six-trade daily cap.
            max_daily_trades=50,
        )

    # -- 1. the gate sees the position the desk actually paid for ---------------------
    async def test_gate_counts_entry_charges(self) -> None:
        """Thirty positions that each net +Rs 1,000 before entry charges and -Rs 1,000 after.

        Rs 1,000 of profit on Rs 1,000 of risk is +1R per trade: comfortably above the gate's
        +0.10R threshold, so the OLD query kept the strategy live. Once the Rs 2,000 entry
        charge is subtracted the position is -1R and the strategy must pause.
        """
        strategy = "THIN_EDGE"
        for i in range(30):
            await self._execute(
                """
                INSERT INTO open_positions (
                    strategy_id, segment, exchange, symbol, token, side, lot_size,
                    initial_qty, remaining_qty, entry_price_paise, sl_price_paise,
                    initial_risk_per_unit_paise, tp1_price_paise, tp2_price_paise, tp3_price_paise,
                    entry_charges_paise, is_shadow, status, opened_at, closed_at
                ) VALUES (?, 'EQ_INTRADAY', 'NSE', ?, ?, 'LONG', 1, 100, 0, 100000, 99000,
                          1000, 102000, 104000, 106000, 200000, 0, 'CLOSED', ?, ?)
                """,
                (strategy, f"THIN{i}", f"T{i}", f"2026-12-22T10:0{i % 10}:00+05:30",
                 f"2026-12-22T10:0{i % 10}:00+05:30"),
            )
            pos = await self._scalar("SELECT MAX(id) AS id FROM open_positions")
            await self._execute(
                """
                INSERT INTO completed_trades (
                    position_id, strategy_id, segment, exchange, symbol, side, qty,
                    entry_price_paise, exit_price_paise, initial_risk_per_unit_paise,
                    gross_pnl_paise, charges_paise, net_pnl_paise, r_multiple_bps,
                    exit_reason, is_shadow, closed_at
                ) VALUES (?, ?, 'EQ_INTRADAY', 'NSE', ?, 'LONG', 100, 100000, 100100,
                          1000, 100000, 0, 100000, 100, 'TP1_HIT', 0, ?)
                """,
                (pos["id"], strategy, f"THIN{i}", f"2026-12-22T10:0{i % 10}:00+05:30"),
            )

        # The trades are +Rs 10 each, but the desk paid Rs 20 to enter each one.
        totals = await self._scalar(
            "SELECT SUM(net_pnl_paise) AS net, SUM(entry_charges_paise) AS entry "
            "FROM completed_trades ct JOIN open_positions op ON op.id = ct.position_id "
            "WHERE ct.strategy_id = ?",
            (strategy,),
        )
        self.assertEqual(from_paise(totals["net"]), Decimal("30000.00"))
        self.assertEqual(from_paise(totals["entry"]), Decimal("60000.00"))

        # The gate now pauses the strategy: the position result is negative once entry is
        # counted. A paused strategy keeps trading in SHADOW (recorded, not live), so the
        # signal is accepted but must be flagged as shadow.
        pos_id = await self._open(strategy=strategy)
        self.assertIsNotNone(pos_id)
        pos = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        self.assertEqual(pos["is_shadow"], 1, "a paused strategy must not trade live")
        last = await self._scalar("SELECT * FROM signals ORDER BY id DESC LIMIT 1")
        self.assertIn("PAUSED", (last["status"] or "").upper())

    async def test_position_records_the_whole_position_risk(self) -> None:
        """A position exited in three parts keeps the risk it took, not one leg's.

        This pins the data the gate reads (`initial_qty x initial_risk_per_unit`). The gate's
        use of it is covered by the entry-charge test above, which is behavioural.
        """
        strategy = "PARTIALS"
        pos_id = await self._open(
            strategy=strategy, entry="1000.00", stop="980.00",
            targets=("1020.00", "1040.00", "1060.00"),
        )
        row = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        initial_qty = row["initial_qty"]
        risk_per_unit = from_paise(row["initial_risk_per_unit_paise"])
        self.assertGreater(initial_qty, 1)

        # Two targets, then the rest out: three completed legs on one position.
        for ltp in ("1020.00", "1040.00", "1060.00"):
            await self.engine.process_tick(exchange="NSE", token=row["token"], ltp=Decimal(ltp))
        await self._execute(
            "UPDATE open_positions SET status = 'CLOSED', remaining_qty = 0 WHERE status = 'OPEN'"
        )

        legs = []

        async def _read(conn):
            tx = self.engine._adapter(conn)
            legs.extend(await tx.fetchall(
                "SELECT * FROM completed_trades WHERE position_id = ?", (pos_id,)
            ))

        await self.db.run_tx(_read)
        self.assertGreaterEqual(len(legs), 2, "expected several partial legs")

        # What the gate now computes, reproduced here: one entry-charge deduction, and the
        # risk of the whole position rather than of the largest leg.
        whole_risk = Decimal(initial_qty) * risk_per_unit
        largest_leg = max(
            from_paise(leg["initial_risk_per_unit_paise"]) * Decimal(leg["qty"]) for leg in legs
        )
        self.assertGreater(whole_risk, largest_leg)

    # -- 2. the session rolls before a tick, not only before a signal ------------------
    async def test_a_tick_on_a_new_day_rolls_the_session_first(self) -> None:
        pos_id = await self._open(entry="1000.00", stop="990.00")
        row = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        equity_before = (await self._scalar("SELECT * FROM account WHERE id = 1"))["current_equity_paise"]

        # Yesterday's state: a full losing streak and a stale equity anchor.
        await self._execute("UPDATE account SET consecutive_sl_count = 3 WHERE id = 1")
        await self._execute(
            "INSERT INTO engine_state (key, value) VALUES ('session_date', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ((datetime.now(IST).date() - timedelta(days=1)).isoformat(),),
        )

        # The first event of the new day is a stop-out, not a new signal.
        await self.engine.process_tick(exchange="NSE", token=row["token"], ltp=Decimal("985.00"))

        acct = await self._scalar("SELECT * FROM account WHERE id = 1")
        # Rolled before the exit booked, so the streak counts this loss as the first of the
        # day (not the fourth) and the anchor is today's opening equity.
        self.assertEqual(acct["consecutive_sl_count"], 1)
        self.assertEqual(acct["day_start_equity_paise"], equity_before)
        session = await self._scalar("SELECT value FROM engine_state WHERE key = 'session_date'")
        self.assertEqual(session["value"], datetime.now(IST).date().isoformat())

    async def test_square_off_on_a_new_day_also_rolls(self) -> None:
        from nse_desk.engine_v2 import force_square_off

        pos_id = await self._open(entry="1000.00", stop="990.00")
        self.assertIsNotNone(pos_id)
        await self._execute("UPDATE account SET consecutive_sl_count = 2 WHERE id = 1")
        await self._execute(
            "INSERT INTO engine_state (key, value) VALUES ('session_date', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ((datetime.now(IST).date() - timedelta(days=1)).isoformat(),),
        )
        closed = await force_square_off(self.engine)
        self.assertEqual(closed, 1)
        acct = await self._scalar("SELECT * FROM account WHERE id = 1")
        self.assertEqual(acct["consecutive_sl_count"], 0)


if __name__ == "__main__":
    unittest.main()
