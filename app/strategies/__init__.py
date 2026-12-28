from __future__ import annotations

# Library generation (v7.1.6): strategies that return a full Signal.
from .base import BaseStrategy, Category, MarketContext, Side, Signal, to_decimal
from .library import ALL_LIBRARY_CLASSES

# Index option strategies: no library equivalent, kept from the previous generation.
from .index_orb_ce_option import IndexOrbCeOptionStrategy
from .index_orb_pe_option import IndexOrbPeOptionStrategy
from .vwap_momentum_option import VwapMomentumOptionStrategy

# Every class the registry builds from. `strategies_registry` remaps six ids and assigns
# buckets; nothing else should need this list.
ALL_STRATEGY_CLASSES = [*ALL_LIBRARY_CLASSES, IndexOrbCeOptionStrategy, IndexOrbPeOptionStrategy, VwapMomentumOptionStrategy]

__all__ = [
    "ALL_LIBRARY_CLASSES",
    "ALL_STRATEGY_CLASSES",
    "BaseStrategy",
    "Category",
    "IndexOrbCeOptionStrategy",
    "IndexOrbPeOptionStrategy",
    "MarketContext",
    "Side",
    "Signal",
    "VwapMomentumOptionStrategy",
    "to_decimal",
]
