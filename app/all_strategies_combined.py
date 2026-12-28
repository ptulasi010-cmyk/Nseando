"""Single-source-of-truth compatibility shim re-exporting the registered strategies from `strategies_registry`."""
from __future__ import annotations

from strategies import ALL_STRATEGY_CLASSES
from strategies_registry import (
    SECTOR_MAP,
    STRATEGY_VERSION,
    resolve_authoritative_sector,
)

try:
    from strategies_registry import STRATEGY_REGISTRY, get_registered_strategies
except ImportError:
    STRATEGY_REGISTRY = {cls.strategy_id: cls for cls in ALL_STRATEGY_CLASSES}

    def get_registered_strategies():
        return list(ALL_STRATEGY_CLASSES)

# The registry is the source of truth for how many strategies exist; this shim no longer
# hard-codes a count that has to be edited every time one is added or retired.
REGISTERED_STRATEGY_COUNT = len(STRATEGY_REGISTRY)
