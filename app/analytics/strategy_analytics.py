from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

MIN_SAMPLE_TRADES = 30


@dataclass(frozen=True, slots=True)
class StrategyStats:
    strategy_id: str
    trade_count: int
    win_rate_pct: Decimal
    expectancy_inr: Decimal
    profit_factor: str
    max_drawdown_inr: Decimal
    low_sample_warning: bool


def compute_strategy_analytics(
    trades: list[tuple[str, Decimal]],
    *,
    min_samples: int = MIN_SAMPLE_TRADES,
) -> list[StrategyStats]:
    """Computes per-strategy win rate, expectancy, profit factor, drawdown, and low-sample warning."""
    grouped: dict[str, list[Decimal]] = defaultdict(list)
    for strategy_id, net_pnl in trades:
        grouped[strategy_id].append(net_pnl)

    results: list[StrategyStats] = []
    for sid in sorted(grouped.keys()):
        pnls = grouped[sid]
        n = len(pnls)
        wins = [p for p in pnls if p > Decimal("0.00")]
        losses = [p for p in pnls if p < Decimal("0.00")]

        gross_wins = sum(wins, Decimal("0.00"))
        gross_losses_abs = sum((-p for p in losses), Decimal("0.00"))
        total_net = sum(pnls, Decimal("0.00"))

        win_rate = ((Decimal(len(wins)) / Decimal(n)) * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        expectancy = (total_net / Decimal(n)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if gross_losses_abs == Decimal("0.00"):
            pf = "INF" if gross_wins > Decimal("0.00") else "0.00"
        else:
            pf = str((gross_wins / gross_losses_abs).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

        equity = Decimal("0.00")
        peak = Decimal("0.00")
        max_dd = Decimal("0.00")
        for p in pnls:
            equity += p
            if equity > peak:
                peak = equity
            dd = peak - equity
            if dd > max_dd:
                max_dd = dd

        results.append(
            StrategyStats(
                strategy_id=sid,
                trade_count=n,
                win_rate_pct=win_rate,
                expectancy_inr=expectancy,
                profit_factor=pf,
                max_drawdown_inr=max_dd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                low_sample_warning=(n < min_samples),
            )
        )
    return results
