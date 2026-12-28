"""
Real 90-day option history loader & Angel One SmartAPI historical candle normalizer.
Enforces explicit data provenance so sample data is never mislabeled as real 90-day history.
"""
from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Literal

from backtest_90d import SimulatedOptionSession


def parse_smartapi_candle_rows(
    candles: Iterable[list | tuple],
    *,
    underlying: Literal["NIFTY", "BANKNIFTY"],
    signal_side: Literal["BUY", "SELL"] = "BUY",
    spot_price: Decimal = Decimal("24500.00"),
    iv_pct: Decimal = Decimal("15.00"),
    half_spread: Decimal = Decimal("0.50"),
    data_source: str = "REAL_ANGEL_ONE_HIST",
) -> list[SimulatedOptionSession]:
    """
    Convert Angel One getCandleData rows [timestamp_iso, open, high, low, close, volume]
    into SimulatedOptionSession records with explicit provenance.
    """
    sessions: list[SimulatedOptionSession] = []
    for row in candles:
        if len(row) < 5:
            continue
        ts_raw, _open_p, high_p, low_p, close_p = row[0], row[1], row[2], row[3], row[4]
        ts = ts_raw if isinstance(ts_raw, datetime) else datetime.fromisoformat(str(ts_raw))
        close_dec = Decimal(str(close_p))
        low_dec = Decimal(str(low_p))
        high_dec = Decimal(str(high_p))
        bid_dec = max(Decimal("0.05"), close_dec - half_spread)
        ask_dec = close_dec + half_spread
        sessions.append(
            SimulatedOptionSession(
                timestamp=ts,
                underlying=underlying,
                spot_price=spot_price,
                signal_side=signal_side,
                bid_premium=bid_dec,
                ask_premium=ask_dec,
                iv_pct=iv_pct,
                exit_bar_ts=ts,
                bar_low_prem=low_dec,
                bar_high_prem=high_dec,
                bar_close_prem=close_dec,
                data_source=data_source,
            )
        )
    return sessions


def load_real_90d_option_csv(
    csv_path: str | Path,
    *,
    required_source: str = "REAL_ANGEL_ONE_HIST",
) -> list[SimulatedOptionSession]:
    """
    Load historical option sessions from CSV and require an explicit non-sample
    data_source tag (defaults to REAL_ANGEL_ONE_HIST) for real 90-day comparisons.
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Historical CSV not found: {path}")

    sessions: list[SimulatedOptionSession] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, r in enumerate(reader, start=2):
            src = (r.get("data_source") or "").strip()
            if src != required_source:
                raise ValueError(
                    f"Row {idx} has data_source={src!r}; expected {required_source!r} "
                    f"(sample/synthetic rows cannot be used as verified 90-day history)."
                )
            und_raw = (r.get("underlying") or "NIFTY").strip().upper()
            und: Literal["NIFTY", "BANKNIFTY"] = "BANKNIFTY" if und_raw == "BANKNIFTY" else "NIFTY"
            side_raw = (r.get("signal_side") or "BUY").strip().upper()
            side: Literal["BUY", "SELL"] = "SELL" if side_raw == "SELL" else "BUY"
            sessions.append(
                SimulatedOptionSession(
                    timestamp=datetime.fromisoformat(r["timestamp"].strip()),
                    underlying=und,
                    spot_price=Decimal(r["spot_price"].strip()),
                    signal_side=side,
                    bid_premium=Decimal(r["bid_premium"].strip()),
                    ask_premium=Decimal(r["ask_premium"].strip()),
                    iv_pct=Decimal(r["iv_pct"].strip()),
                    exit_bar_ts=datetime.fromisoformat(r["exit_bar_ts"].strip()),
                    bar_low_prem=Decimal(r["bar_low_prem"].strip()),
                    bar_high_prem=Decimal(r["bar_high_prem"].strip()),
                    bar_close_prem=Decimal(r["bar_close_prem"].strip()),
                    expiry_date=(r.get("expiry_date") or "2026-12-03").strip(),
                    expiry_code=(r.get("expiry_code") or "26D03").strip(),
                    is_expiry_day=(r.get("is_expiry_day") or "false").strip().lower() == "true",
                    data_source=src,
                )
            )
    return sessions
