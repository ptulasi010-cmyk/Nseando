"""The strategy library imported in v7.1.6, registered through strategies_registry.

Each strategy carries its own entry, stop and target (a `Signal`), rather than returning a
bare verdict for the desk to wrap in a generic plan. `strategies_registry` adapts them to the
desk's `MarketBarContext`; see `LIB_ID_MAP` there for the six that keep their historical ids.
"""
from __future__ import annotations

from typing import List, Type

from .base import BaseStrategy, Category, MarketContext, Side, Signal, to_decimal
from .intraday_champions import (
    AzizVwapSetupStrategy,
    KotegawaMeanRevStrategy,
    KullamaggiOrbStrategy,
    RaschkeAdxPullbackStrategy,
    SchwartzBreadthMomentumStrategy,
)
from .intraday_momentum import (
    BearBandScreenerStrategy,
    BullBandScreenerStrategy,
    GapAndGoStrategy,
    GapFadeShortStrategy,
    VwapBreakdownShortStrategy,
)
from .options_and_mr import (
    BollingerMeanRevStrategy,
    HighIvIronCondorProxyStrategy,
    LowIvStraddleBreakoutProxyStrategy,
    RsiOverboughtShortStrategy,
)
from .swing_trend import (
    BollingerBreakoutSwingStrategy,
    BreakdownSwingShortStrategy,
    EmaCrossSwingStrategy,
    GoldenSlopeTrendStrategy,
    PullbackToSma50Strategy,
)

ALL_LIBRARY_CLASSES: List[Type[BaseStrategy]] = [
    KullamaggiOrbStrategy,
    RaschkeAdxPullbackStrategy,
    KotegawaMeanRevStrategy,
    AzizVwapSetupStrategy,
    SchwartzBreadthMomentumStrategy,
    GapAndGoStrategy,
    GapFadeShortStrategy,
    BullBandScreenerStrategy,
    BearBandScreenerStrategy,
    VwapBreakdownShortStrategy,
    EmaCrossSwingStrategy,
    GoldenSlopeTrendStrategy,
    BollingerBreakoutSwingStrategy,
    PullbackToSma50Strategy,
    BreakdownSwingShortStrategy,
    BollingerMeanRevStrategy,
    RsiOverboughtShortStrategy,
    HighIvIronCondorProxyStrategy,
    LowIvStraddleBreakoutProxyStrategy,
]

__all__ = ["ALL_LIBRARY_CLASSES", "BaseStrategy", "Category", "MarketContext", "Side", "Signal", "to_decimal"]
