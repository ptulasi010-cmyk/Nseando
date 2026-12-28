from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class ClosedPaperTrade:
    trade_date: str
    bucket: str        # "INTRADAY" | "SWING" | "OPTIONS"
    strategy_id: str
    gross_pnl_inr: Decimal
    drag_inr: Decimal
    net_pnl_inr: Decimal


def summarize_day_wise(trades: list[ClosedPaperTrade]) -> list[dict[str, str]]:
    by_day: dict[str, list[ClosedPaperTrade]] = defaultdict(list)
    for t in trades:
        by_day[t.trade_date].append(t)

    cum_net = Decimal("0.00")
    output: list[dict[str, str]] = []
    for d in sorted(by_day.keys()):
        day_trades = by_day[d]
        i_cnt = sum(1 for x in day_trades if x.bucket == "INTRADAY")
        s_cnt = sum(1 for x in day_trades if x.bucket == "SWING")
        o_cnt = sum(1 for x in day_trades if x.bucket == "OPTIONS")
        gross = sum((x.gross_pnl_inr for x in day_trades), Decimal("0.00"))
        drag = sum((x.drag_inr for x in day_trades), Decimal("0.00"))
        net = sum((x.net_pnl_inr for x in day_trades), Decimal("0.00"))
        cum_net += net
        output.append(
            {
                "trade_date": d,
                "buckets": f"I:{i_cnt}/5 S:{s_cnt}/3 O:{o_cnt} ({len(day_trades)}/15)",
                "gross_pnl_inr": f"{gross:.2f}",
                "drag_inr": f"{drag:.2f}",
                "net_pnl_inr": f"{net:.2f}",
                "cum_net_pnl_inr": f"{cum_net:.2f}",
            }
        )
    return output
