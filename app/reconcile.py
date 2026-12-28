from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from daily_summary import ClosedPaperTrade, summarize_day_wise


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    is_balanced: bool
    db_trade_count: int
    journal_trade_count: int
    ledger_net_total_inr: Decimal
    journal_net_total_inr: Decimal
    mismatches: list[str]


def reconcile_db_ledger_journal(
    *,
    db_signal_ids: list[str],
    ledger_net_pnls: list[Decimal],
    journal_trades: list[ClosedPaperTrade],
) -> ReconciliationReport:
    mismatches: list[str] = []
    if len(db_signal_ids) != len(set(db_signal_ids)):
        mismatches.append("DUPLICATE_SIGNAL_IDS_IN_DB")

    journal_ids = [f"J-{i}" for i in range(len(journal_trades))]
    if len(db_signal_ids) != len(journal_trades):
        mismatches.append(f"COUNT_MISMATCH: db={len(db_signal_ids)} vs journal={len(journal_trades)}")

    ledger_sum = sum(ledger_net_pnls, Decimal("0.00")).quantize(Decimal("0.01"))
    journal_sum = sum((t.net_pnl_inr for t in journal_trades), Decimal("0.00")).quantize(Decimal("0.01"))
    if ledger_sum != journal_sum:
        mismatches.append(f"PNL_MISMATCH: ledger={ledger_sum} vs journal={journal_sum}")

    _ = summarize_day_wise(journal_trades)
    return ReconciliationReport(
        is_balanced=(len(mismatches) == 0),
        db_trade_count=len(db_signal_ids),
        journal_trade_count=len(journal_trades),
        ledger_net_total_inr=ledger_sum,
        journal_net_total_inr=journal_sum,
        mismatches=mismatches,
    )
