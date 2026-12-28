# v7.0.8 Regression Test Repair Notes

## Scope
This is a narrowly scoped test-harness repair. It does not claim to complete the v7.1 institutional reliability upgrade.

## Defect reproduced
The full pytest suite failed in `tests/test_telegram_all_alerts_v705.py`, while that test passed in isolation. Other tests reload `app.main`; the test had imported `notifier` and `scanner` objects directly before those reloads. The route functions resolve globals from the reloaded module namespace, so the test patched/populated stale object references.

## Repair
The test now imports the `app.main` module and references `app_main.notifier` and `app_main.scanner` at execution time. This aligns the patched objects with the objects used by the route functions after module reload.

## Validation in this environment
- `python -m pytest -q --tb=short`: **152 passed, 1 skipped, 40 subtests passed**.
- `python -m compileall -q .`: passed.
- `python guardrail_audit.py`: completed without reported violations (the script emits no summary output).

## Not validated
No authenticated Angel One credentials, live market-data subscription, exchange data entitlement, or production Telegram credentials were available/used. No real-money execution was attempted. The project remains paper-only. This patch does not certify strategy profitability, data-feed correctness, production security, or deployment readiness.
