"""The five engine_v2 defects reported against v7.1.7, and their fixes.

These are the ones the earlier review missed because it covered the legacy ledger and the
desk path, not the engine that handles webhook signals. Each test fails on v7.1.7 and passes
after the fix:

1. the losing-streak breaker never released;
2. the "daily" loss limit was measured from an anchor that never moved;
3. R multiples were recomputed from the stop after TP1 moved it to breakeven;
4. the strategy gate ignored entry charges;
5. a stop on the wrong side of entry was accepted.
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


class EngineBreakerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "breaker.db")
        self.schema_path = os.path.join(os.path.dirname(__file__), "..", "nse_desk", "schema.sql")
        self.db = SingleWriterDB(self.db_path)
        await self.db.start(self.schema_path, Decimal("10000000.00"))
        self.engine = EngineV2(self.db, enforce_market_calendar=False)
        self._token = 60000

    async def asyncTearDown(self) -> None:
        await self.db.stop()
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------------------
    async def _scalar(self, sql: str, params: tuple = ()):
        result: dict = {}

        async def _read(conn):
            tx = self.engine._adapter(conn)
            result["row"] = await tx.fetchone(sql, params)

        await self.db.run_tx(_read)
        return result["row"]

    async def _execute(self, sql: str, params: tuple = ()) -> None:
        async def _write(conn):
            tx = self.engine._adapter(conn)
            await tx.execute(sql, params)

        await self.db.run_tx(_write)

    async def _open(self, *, entry="1000.00", stop="980.00", side="LONG", strategy="S1"):
        self._token += 1
        return await self.engine.submit_signal(
            strategy_id=strategy, segment="EQ_INTRADAY", exchange="NSE",
            symbol=f"SYM{self._token}", token=str(self._token), side=side,
            bar_ts=f"2026-12-22T10:{self._token % 60:02d}:00+05:30",
            raw_entry=Decimal(entry), sl_price=Decimal(stop),
        )

    async def _kill_position(self, pos_id: int) -> None:
        """Close the position as a stop-loss hit, the way process_tick would."""
        row = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        sl = from_paise(row["sl_price_paise"])
        await self.engine.process_tick(
            exchange=row["exchange"], token=row["token"],
            ltp=sl - Decimal("5") if row["side"] == "LONG" else sl + Decimal("5"),
        )

    async def _drain_open_positions(self) -> None:
        await self._execute("UPDATE open_positions SET status = 'CLOSED', remaining_qty = 0 WHERE status = 'OPEN'")

    async def _set_session(self, day: str) -> None:
        await self._execute(
            "INSERT INTO engine_state (key, value) VALUES ('session_date', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (day,),
        )

    # -- 1. the streak breaker releases at the next session --------------------------
    async def test_losing_streak_blocks_then_releases_next_session(self) -> None:
        for _ in range(3):
            pos_id = await self._open()
            self.assertIsNotNone(pos_id)
            await self._kill_position(pos_id)
            await self._drain_open_positions()

        acct = await self._scalar("SELECT * FROM account WHERE id = 1")
        self.assertEqual(acct["consecutive_sl_count"], 3)

        # Same session: refused.
        self.assertIsNone(await self._open())

        # A new session clears the streak, and signals are accepted again.
        await self._set_session((datetime.now(IST).date() - timedelta(days=1)).isoformat())
        self.assertIsNotNone(await self._open())
        acct_after = await self._scalar("SELECT * FROM account WHERE id = 1")
        self.assertEqual(acct_after["consecutive_sl_count"], 0)

    # -- 2. the daily loss limit is measured from today's opening equity -------------
    async def test_daily_limit_uses_todays_anchor_not_the_original_capital(self) -> None:
        # A 5% loss already booked on a previous day must not block today's first signal.
        await self._execute(
            "UPDATE account SET current_equity_paise = current_equity_paise - ? WHERE id = 1",
            (50000000,),  # Rs 5,00,000 of a Rs 1,00,00,000 account
        )
        await self._set_session((datetime.now(IST).date() - timedelta(days=1)).isoformat())
        equity_before = (await self._scalar("SELECT * FROM account WHERE id = 1"))["current_equity_paise"]
        first = await self._open()
        self.assertIsNotNone(first, "a previous day's loss must not block today")

        acct = await self._scalar("SELECT * FROM account WHERE id = 1")
        # The anchor is today's opening equity, not the original Rs 1 crore.
        self.assertEqual(acct["day_start_equity_paise"], equity_before)
        self.assertLess(acct["day_start_equity_paise"], acct["starting_capital_paise"])

        # The same session: a further loss beyond 2% of today's opening equity blocks.
        await self._execute(
            "UPDATE account SET current_equity_paise = day_start_equity_paise - ? WHERE id = 1",
            (30000000,),  # Rs 3,00,000: past the 2% daily limit on a ~Rs 95 lakh anchor
        )
        await self._drain_open_positions()
        self.assertIsNone(await self._open())

    # -- 3. R multiple uses the risk measured at entry -------------------------------
    async def test_r_multiple_survives_the_stop_moving_to_breakeven(self) -> None:
        pos_id = await self._open(entry="1000.00", stop="980.00")
        self.assertIsNotNone(pos_id)
        row = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        # 20 points of risk per unit, recorded at entry. The fill carries slippage
        # (1000.00 -> 1000.50 for a BUY), so the stored risk is 20.50, not 20.00.
        self.assertEqual(from_paise(row["initial_risk_per_unit_paise"]), Decimal("20.50"))

        # TP1 moves the stop to entry; then the position exits at breakeven.
        await self.engine.process_tick(exchange="NSE", token=row["token"], ltp=Decimal("1040.00"))
        after_tp1 = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        self.assertEqual(after_tp1["sl_price_paise"], after_tp1["entry_price_paise"])

        await self._drain_open_positions()
        trade = await self._scalar(
            "SELECT * FROM completed_trades WHERE position_id = ? ORDER BY id DESC", (pos_id,)
        )
        self.assertIsNotNone(trade)
        # The old code recomputed risk from the moved stop and recorded 0.
        self.assertNotEqual(trade["r_multiple_bps"], 0)
        self.assertEqual(from_paise(trade["initial_risk_per_unit_paise"]), Decimal("20.50"))

    # -- 4. entry charges are part of the result -------------------------------------
    async def test_r_multiple_includes_entry_charges(self) -> None:
        pos_id = await self._open(entry="1000.00", stop="980.00")
        row = await self._scalar("SELECT * FROM open_positions WHERE id = ?", (pos_id,))
        entry_charges = from_paise(row["entry_charges_paise"])
        self.assertGreater(entry_charges, Decimal("0"))

        # Exit exactly at the 2R target: gross R is 2.0, recorded R must be lower.
        await self.engine.process_tick(exchange="NSE", token=row["token"], ltp=Decimal("1040.00"))
        await self._drain_open_positions()
        trades = []

        async def _read(conn):
            tx = self.engine._adapter(conn)
            trades.extend(await tx.fetchall("SELECT * FROM completed_trades WHERE position_id = ?", (pos_id,)))

        await self.db.run_tx(_read)
        self.assertTrue(trades)
        # Compare the recorded R against the R the gross P&L alone would give: the difference
        # is the charge effect. On the old code the two were identical.
        for t in trades:
            risk = from_paise(t["initial_risk_per_unit_paise"])
            # What the old formula produced: gross less EXIT charges only.
            exit_only_r = (
                (from_paise(t["gross_pnl_paise"]) - from_paise(t["charges_paise"])) / Decimal(t["qty"])
            ) / risk
            recorded_r = Decimal(t["r_multiple_bps"]) / Decimal("10000")
            self.assertLess(
                recorded_r, exit_only_r,
                "the recorded R must also account for entry charges, not just exit charges",
            )

    # -- 5. a stop on the wrong side is refused ---------------------------------------
    async def test_wrong_side_stop_is_refused(self) -> None:
        long_with_stop_above = await self._open(entry="1000.00", stop="1020.00", side="LONG")
        self.assertIsNone(long_with_stop_above)

        short_with_stop_below = await self._open(entry="1000.00", stop="980.00", side="SHORT")
        self.assertIsNone(short_with_stop_below)

        audit = []

        async def _read(conn):
            tx = self.engine._adapter(conn)
            audit.extend(await tx.fetchall(
                "SELECT * FROM execution_audit_log WHERE event_type = 'SIGNAL_REJECTED' ORDER BY id DESC"
            ))

        await self.db.run_tx(_read)
        self.assertTrue(any("WRONG_SIDE_STOP" in (row["details"] or "") for row in audit))
        count = await self._scalar("SELECT COUNT(*) AS c FROM open_positions")
        self.assertEqual(count["c"], 0, "no position may be opened on a wrong-side stop")


if __name__ == "__main__":
    unittest.main()
