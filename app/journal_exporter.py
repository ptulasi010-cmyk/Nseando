"""Multi-sheet Excel (.xlsx) journal exporter for Node709 (PAPER_ONLY)."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from daily_summary import ClosedPaperTrade, summarize_day_wise


def export_journal_to_xlsx(
    trades: Iterable[ClosedPaperTrade],
    output_path: str | Path,
    *,
    shadow_decisions: Iterable[dict[str, object]] = (),
    strategy_accounts: Iterable[dict[str, object]] = (),
    regime_events: Iterable[dict[str, object]] = (),
) -> Path:
    from openpyxl import Workbook

    trade_list = list(trades)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()
    ws_trades = wb.active
    ws_trades.title = "ClosedTrades"
    ws_trades.append(["trade_date", "bucket", "strategy_id", "gross_pnl_inr", "drag_inr", "net_pnl_inr"])
    for t in trade_list:
        ws_trades.append([
            t.trade_date,
            t.bucket,
            t.strategy_id,
            str(t.gross_pnl_inr),
            str(t.drag_inr),
            str(t.net_pnl_inr),
        ])

    ws_days = wb.create_sheet("DailySummary")
    ws_days.append(["trade_date", "buckets", "gross_pnl_inr", "drag_inr", "net_pnl_inr", "cum_net_pnl_inr"])
    for row in summarize_day_wise(trade_list):
        ws_days.append([
            row["trade_date"],
            row["buckets"],
            row["gross_pnl_inr"],
            row["drag_inr"],
            row["net_pnl_inr"],
            row["cum_net_pnl_inr"],
        ])

    ws_shadow = wb.create_sheet("ShadowDecisions")
    ws_shadow.append(["timestamp_ist", "symbol", "strategy_id", "bucket", "decision", "reason_code"])
    for d in shadow_decisions:
        ws_shadow.append([
            str(d.get("timestamp_ist", "")),
            str(d.get("symbol", "")),
            str(d.get("strategy_id", "")),
            str(d.get("bucket", "")),
            str(d.get("decision", "")),
            str(d.get("reason_code", "")),
        ])

    ws_accts = wb.create_sheet("StrategyAccounts")
    ws_accts.append(["strategy_id", "allocated_capital_inr", "cash_inr", "equity_inr", "realized_pnl_inr", "closed_count"])
    for a in strategy_accounts:
        ws_accts.append([
            str(a.get("strategy_id", "")),
            str(a.get("allocated_capital_inr", "")),
            str(a.get("cash_inr", "")),
            str(a.get("equity_inr", "")),
            str(a.get("realized_pnl_inr", "")),
            str(a.get("closed_count", "")),
        ])

    ws_reg = wb.create_sheet("RegimeLog")
    ws_reg.append(["timestamp_ist", "regime_state", "risk_multiplier", "reason"])
    for r in regime_events:
        ws_reg.append([
            str(r.get("timestamp_ist", "")),
            str(r.get("regime_state", "")),
            str(r.get("risk_multiplier", "")),
            str(r.get("reason", "")),
        ])

    wb.save(out)
    return out
