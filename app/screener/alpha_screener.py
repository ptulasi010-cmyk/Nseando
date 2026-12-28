"""Alpha I momentum screener (relative strength + volume surge)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, List


@dataclass(frozen=True)
class AlphaSnapshot:
    symbol: str
    close: Decimal
    prev_close: Decimal
    vwap: Decimal
    volume: Decimal
    avg_volume_20: Decimal
    atr_14: Decimal
    adx_14: Decimal
    benchmark_pct_change: Decimal = Decimal("0.0")


@dataclass(frozen=True)
class AlphaCandidate:
    symbol: str
    stock_pct_change: Decimal
    excess_return: Decimal
    relative_volume: Decimal
    alpha_score: Decimal


class AlphaMomentumScreener:
    def __init__(
        self,
        min_excess_pct: Decimal = Decimal("1.5"),
        min_rel_vol: Decimal = Decimal("1.5"),
        min_adx: Decimal = Decimal("22.0"),
    ) -> None:
        self.min_excess_pct = min_excess_pct
        self.min_rel_vol = min_rel_vol
        self.min_adx = min_adx

    def scan(self, snapshots: Iterable[AlphaSnapshot]) -> List[AlphaCandidate]:
        candidates: List[AlphaCandidate] = []
        for snap in snapshots:
            if snap.prev_close <= Decimal("0") or snap.avg_volume_20 <= Decimal("0"):
                continue
            pct = ((snap.close - snap.prev_close) / snap.prev_close) * Decimal("100")
            excess = pct - snap.benchmark_pct_change
            rel_vol = snap.volume / snap.avg_volume_20
            if (
                excess >= self.min_excess_pct
                and rel_vol >= self.min_rel_vol
                and snap.adx_14 >= self.min_adx
                and snap.close > snap.vwap
            ):
                score = (excess * Decimal("0.5")) + (rel_vol * Decimal("2.0")) + (snap.adx_14 * Decimal("0.1"))
                candidates.append(
                    AlphaCandidate(
                        symbol=snap.symbol,
                        stock_pct_change=pct.quantize(Decimal("0.01")),
                        excess_return=excess.quantize(Decimal("0.01")),
                        relative_volume=rel_vol.quantize(Decimal("0.01")),
                        alpha_score=score.quantize(Decimal("0.01")),
                    )
                )
        candidates.sort(key=lambda c: c.alpha_score, reverse=True)
        return candidates
