from __future__ import annotations

from decimal import Decimal

INDEX_SYMBOLS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}


class IndexOrbPeOptionStrategy:
    strategy_id = "INDEX_ORB_PE_OPTION"
    name = "Index 15m ORB Bearish Option Buyer"
    default_bucket = "OPTIONS"

    def evaluate(self, c) -> tuple[bool, str, str]:
        is_index = c.symbol.upper() in INDEX_SYMBOLS
        ok = (
            is_index
            and c.ltp < c.orb_15m_low
            and c.ltp < c.vwap
            and c.adx_14 >= Decimal("22.0")
            and c.rvol >= Decimal("1.4")
        )
        return ok, "BUY", "Bearish index 15m ORB breakdown below VWAP for ATM/ITM PE buy"
