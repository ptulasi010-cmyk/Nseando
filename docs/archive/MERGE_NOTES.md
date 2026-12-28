# Node709-Master Unified Archive

This master archive merges `Node709-main` (19 modular strategies, Angel One adapters, 90-day pipeline, frontend dashboard, and Telegram notifier) with `NSE-paper-trading-main` (`engine_v2`, `SingleWriterDB`, `guards`, `pause_gate`, `stabilizer`, `regime_filter`, `sector_rotation`, `ws_router`, and TradingView v6 webhook support).

## Layout
- `app/app/main.py`: Primary FastAPI application & dashboard entry point (also mounts `/nse-desk` webhook routes).
- `app/nse_desk/`: Merged `NSE-paper-trading-main` modules (`engine_v2.py`, `db.py`, `schema.sql`, `cost_calculator.py`, `guards.py`, `pause_gate.py`, `stabilizer.py`, `regime_filter.py`, `sector_rotation.py`, `rotation_bridge.py`, `ws_router.py`, `market_data.py`, `webhook_handler.py`, `unified_webhook_bridge.py`, `desk_main.py`).
- `app/pinescript/`: Contains both `nifty200_paper_scanner_v5_4.pine` and `tv_nse_desk_webhook_v6.pine`.
- `app/tests/`: Contains the full `Node709-main` test suite plus `test_engine_v2.py`.
