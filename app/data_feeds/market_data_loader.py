from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True, slots=True)
class BrokerFeedConfig:
    provider: str
    client_id: str | None = None
    api_key: str | None = None
    ws_url: str = ""
    paper_only: bool = True


@dataclass(frozen=True, slots=True)
class HistoricalOptionBar:
    timestamp: datetime
    underlying: str
    spot_price: Decimal
    signal_side: str
    bid_premium: Decimal
    ask_premium: Decimal
    iv_pct: Decimal
    exit_bar_ts: datetime
    bar_low_prem: Decimal
    bar_high_prem: Decimal
    bar_close_prem: Decimal
    data_source: str = "HISTORICAL_CSV"


class DhanFeedAdapter:
    def __init__(self, config: BrokerFeedConfig) -> None:
        self.config = config

    def build_subscription_payload(self, security_ids: Iterable[str]) -> dict[str, object]:
        return {
            "mode": "PAPER_ONLY",
            "broker": "DHAN",
            "request_code": 21,
            "instrument_count": len(list(security_ids)),
        }


class AngelOneFeedAdapter:
    def __init__(self, config: BrokerFeedConfig) -> None:
        self.config = config

    def build_subscription_payload(self, tokens: Iterable[str]) -> dict[str, object]:
        return {
            "mode": "PAPER_ONLY",
            "broker": "ANGEL_ONE",
            "action": 1,
            "mode_code": 2,
            "token_count": len(list(tokens)),
        }


class BinanceFeedAdapter:
    def __init__(self, config: BrokerFeedConfig) -> None:
        self.config = config

    def build_stream_url(self, streams: Iterable[str]) -> str:
        joined = "/".join(s.lower() for s in streams)
        base = self.config.ws_url or "wss://stream.binance.com:9443/stream"
        return f"{base}?streams={joined}"


def load_historical_option_bars(csv_path: str | Path) -> list[HistoricalOptionBar]:
    """Loads real historical option premium bars from CSV for 90-day backtesting."""
    path = Path(csv_path)
    bars: list[HistoricalOptionBar] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            bars.append(
                HistoricalOptionBar(
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                    underlying=row["underlying"].strip().upper(),
                    spot_price=Decimal(row["spot_price"]),
                    signal_side=row["signal_side"].strip().upper(),
                    bid_premium=Decimal(row["bid_premium"]),
                    ask_premium=Decimal(row["ask_premium"]),
                    iv_pct=Decimal(row["iv_pct"]),
                    exit_bar_ts=datetime.fromisoformat(row["exit_bar_ts"]),
                    bar_low_prem=Decimal(row["bar_low_prem"]),
                    bar_high_prem=Decimal(row["bar_high_prem"]),
                    bar_close_prem=Decimal(row["bar_close_prem"]),
                    data_source=row.get("data_source", "HISTORICAL_CSV").strip() or "HISTORICAL_CSV",
                )
            )
    return bars
