from __future__ import annotations

from decimal import Decimal

INDEX_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}


class VwapMomentumOptionStrategy:
    strategy_id = "VWAP_MOMENTUM_OPTION"
    name = "VWAP Momentum Option Buyer"
    default_bucket = "OPTIONS"

    def evaluate(self, c) -> tuple[bool, str, str]:
        is_index = c.symbol.upper() in INDEX_SYMBOLS
        ok = (
            is_index
            and c.ltp > c.vwap
            and c.ltp > c.ema_20
            and c.rsi_14 >= Decimal("58.0")
            and c.rvol >= Decimal("1.5")
        )
        return ok, "BUY", "Sustained index VWAP + 20-EMA momentum impulse for option buying"
