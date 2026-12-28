from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from assistant_tool_router import format_sse_event, run_assistant_turn  # noqa: E402


class TestAssistantToolRouter(unittest.TestCase):
    def test_allowlisted_tools_and_bounded_steps(self) -> None:
        res = run_assistant_turn(
            "Check Nifty 200 snapshot and sweep gate",
            requested_tools=[
                {"name": "nifty200_snapshot", "arguments": {"effective_date": "2026-03-31"}},
                {"name": "sweep_gate_preview", "arguments": {"symbol": "RELIANCE"}},
                {"name": "arbitrary_exec", "arguments": {}},
            ],
            max_tool_steps=3,
        )
        self.assertEqual(res.mode, "PAPER_ONLY")
        self.assertEqual(len(res.tool_calls_executed), 3)
        self.assertEqual(res.tool_calls_executed[0]["status"], "OK")
        self.assertEqual(res.tool_calls_executed[1]["status"], "OK")
        self.assertEqual(res.tool_calls_executed[2]["status"], "REJECTED_UNKNOWN_TOOL")

    def test_sse_formatting(self) -> None:
        frame = format_sse_event("token", {"text": "hello"})
        self.assertTrue(frame.startswith("data: "))
        self.assertTrue(frame.endswith("\n\n"))


if __name__ == "__main__":
    unittest.main()
