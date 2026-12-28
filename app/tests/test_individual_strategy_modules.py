from __future__ import annotations

import importlib
import unittest
from pathlib import Path

from strategies import ALL_STRATEGY_CLASSES
from strategies_registry import STRATEGY_REGISTRY


class IndividualStrategyModulesTests(unittest.TestCase):
    """Every strategy must be a real class in a real module, reachable from the registry.

    The earlier version required one file per strategy id (`strategies/<id>.py`). The
    library added in v7.1.6 groups related strategies into modules, so the check is now
    that each class resolves to a module file that exists.
    """

    def test_all_registered_strategies_have_a_real_module(self) -> None:
        self.assertEqual(len(ALL_STRATEGY_CLASSES), 22)
        self.assertEqual(len(STRATEGY_REGISTRY), 22)
        for cls in ALL_STRATEGY_CLASSES:
            self.assertIn(cls.strategy_id, STRATEGY_REGISTRY)
            module = importlib.import_module(cls.__module__)
            self.assertTrue(Path(module.__file__).exists(), f"Missing module for {cls.strategy_id}")
            self.assertTrue(callable(cls().evaluate), f"{cls.strategy_id} has no evaluate()")

    def test_ids_are_unique_and_clustered(self) -> None:
        from strategies_registry import STRATEGY_CLUSTERS

        ids = [cls().strategy_id for cls in ALL_STRATEGY_CLASSES]
        self.assertEqual(len(ids), len(set(ids)))
        for sid in ids:
            self.assertIn(sid, STRATEGY_CLUSTERS)


if __name__ == "__main__":
    unittest.main()
