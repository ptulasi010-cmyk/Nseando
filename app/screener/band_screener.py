"""+3% to +6% bullish and -3% to -6% bearish band screener (strict Decimal math)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Iterable, List, Literal, Optional


class BandType(str, Enum):
    BULL_3_TO_6 = "BULL_3_TO_6"
    BEAR_3_TO_6 = "BEAR_3_TO_6"


@dataclass(frozen=True)
class BandSnapshot:
    symbol: str
    prev_close: Decimal
    session_open: Decimal
    last_price: Decimal
    volume: Decimal
    avg_volume_20: Decimal
    vwap: Decimal


@dataclass(frozen=True)
class BandCandidate:
    symbol: str
    band_type: BandType
    pct_change: Decimal
    basis: Literal["prev_close", "session_open"]
    relative_volume: Decimal
    above_vwap: bool
    last_price: Decimal


class BandScreener:
    def __init__(
        self,
        min_pct: Decimal = Decimal("3.0"),
        max_pct: Decimal = Decimal("6.0"),
        min_rel_vol: Decimal = Decimal("1.2"),
        basis: Literal["prev_close", "session_open"] = "prev_close",
    ) -> None:
        self.min_pct = min_pct
        self.max_pct = max_pct
        self.min_rel_vol = min_rel_vol
        self.basis = basis

    def _compute_pct(self, snap: BandSnapshot) -> Optional[Decimal]:
        anchor = snap.prev_close if self.basis == "prev_close" else snap.session_open
        if anchor <= Decimal("0"):
            return None
        return ((snap.last_price - anchor) / anchor) * Decimal("100")

    def scan(self, snapshots: Iterable[BandSnapshot]) -> List[BandCandidate]:
        results: List[BandCandidate] = []
        for snap in snapshots:
            pct = self._compute_pct(snap)
            if pct is None or snap.avg_volume_20 <= Decimal("0"):
                continue
            rel_vol = snap.volume / snap.avg_volume_20
            if rel_vol < self.min_rel_vol:
                continue

            if self.min_pct <= pct <= self.max_pct and snap.last_price >= snap.vwap:
                results.append(
                    BandCandidate(
                        symbol=snap.symbol,
                        band_type=BandType.BULL_3_TO_6,
                        pct_change=pct.quantize(Decimal("0.01")),
                        basis=self.basis,
                        relative_volume=rel_vol.quantize(Decimal("0.01")),
                        above_vwap=True,
                        last_price=snap.last_price.quantize(Decimal("0.01")),
                    )
                )
            elif -self.max_pct <= pct <= -self.min_pct and snap.last_price <= snap.vwap:
                results.append(
                    BandCandidate(
                        symbol=snap.symbol,
                        band_type=BandType.BEAR_3_TO_6,
                        pct_change=pct.quantize(Decimal("0.01")),
                        basis=self.basis,
                        relative_volume=rel_vol.quantize(Decimal("0.01")),
                        above_vwap=False,
                        last_price=snap.last_price.quantize(Decimal("0.01")),
                    )
                )
        results.sort(key=lambda c: abs(c.pct_change), reverse=True)
        return results
