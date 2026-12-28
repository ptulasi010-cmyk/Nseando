"""Strict Decimal-safe base contract for all 19 NIFTY 200 strategies."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Dict, Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class Category(str, Enum):
    INTRADAY = "INTRADAY"
    SWING = "SWING"
    OPTIONS = "OPTIONS"


def to_decimal(value: Decimal | int | str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        raise TypeError("Float values are forbidden; pass Decimal, int, or str.")
    return Decimal(str(value))


@dataclass(frozen=True)
class MarketContext:
    symbol: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    prev_close: Decimal
    volume: Decimal
    avg_volume_20: Decimal
    vwap: Decimal
    ema_9: Decimal
    ema_20: Decimal
    sma_25: Decimal
    sma_50: Decimal
    atr_14: Decimal
    adx_14: Decimal
    rsi_14: Decimal
    orb_high: Decimal
    orb_low: Decimal
    bb_upper: Decimal
    bb_lower: Decimal
    iv_rank: Decimal = Decimal("50")
    breadth_adv_dec: Decimal = Decimal("1.0")
    extra: Dict[str, Decimal] = field(default_factory=dict)

    @property
    def pct_from_prev_close(self) -> Decimal:
        if self.prev_close == Decimal("0"):
            return Decimal("0")
        return ((self.close - self.prev_close) / self.prev_close) * Decimal("100")


@dataclass(frozen=True)
class Signal:
    strategy_id: str
    symbol: str
    side: Side
    entry_price: Decimal
    stop_loss: Decimal
    target_price: Decimal
    confidence: Decimal
    reason: str
    rr_multiple: Decimal = Decimal("2.0")


class BaseStrategy(ABC):
    strategy_id: str
    display_name: str
    category: Category
    default_rr: Decimal = Decimal("2.0")

    @abstractmethod
    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        """Return a Signal if entry criteria match, else None."""
        raise NotImplementedError

    def _build_signal(
        self,
        ctx: MarketContext,
        side: Side,
        stop_loss: Decimal,
        confidence: Decimal,
        reason: str,
        rr_multiple: Optional[Decimal] = None,
    ) -> Optional[Signal]:
        rr = rr_multiple if rr_multiple is not None else self.default_rr
        entry = ctx.close
        risk = (entry - stop_loss) if side == Side.BUY else (stop_loss - entry)
        if risk <= Decimal("0"):
            return None
        target = (entry + risk * rr) if side == Side.BUY else (entry - risk * rr)
        return Signal(
            strategy_id=self.strategy_id,
            symbol=ctx.symbol,
            side=side,
            entry_price=entry.quantize(Decimal("0.01")),
            stop_loss=stop_loss.quantize(Decimal("0.01")),
            target_price=target.quantize(Decimal("0.01")),
            confidence=confidence.quantize(Decimal("0.01")),
            reason=reason,
            rr_multiple=rr,
        )
