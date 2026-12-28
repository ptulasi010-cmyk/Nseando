"""
Authenticated Angel One SmartWebSocketV2 read-only market feed client and tick-to-bar aggregator.
Designed strictly for read-only market data ingestion in PAPER_ONLY mode.
"""
from __future__ import annotations

from candle_builder import CandleBuilder

import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True, slots=True)
class SmartWebSocketV2Auth:
    api_key: str
    client_code: str
    feed_token: str
    jwt_token: str
    read_only: bool = True


@dataclass(frozen=True, slots=True)
class NormalizedTick:
    symbol: str
    token: str
    ltp: Decimal
    volume: int
    timestamp_ist: datetime
    mode: int = 1  # 1 = LTP, 2 = Quote, 3 = SnapQuote


@dataclass
class LiveCandleBar:
    symbol: str
    token: str
    open_price: Decimal
    high_price: Decimal
    low_price: Decimal
    close_price: Decimal
    volume: int
    tick_count: int
    start_ts: datetime
    last_ts: datetime

    def update_with_tick(self, tick: NormalizedTick) -> None:
        if tick.ltp > self.high_price:
            self.high_price = tick.ltp
        if tick.ltp < self.low_price:
            self.low_price = tick.ltp
        self.close_price = tick.ltp
        self.volume = max(self.volume, tick.volume)
        self.tick_count += 1
        self.last_ts = tick.timestamp_ist


class SmartWebSocketV2ReadOnlyFeed:
    """
    Authenticated read-only SmartWebSocketV2 session wrapper that normalizes incoming
    tick packets into Decimal NormalizedTick objects and builds live bars per token/symbol.
    """

    def __init__(
        self,
        auth: SmartWebSocketV2Auth,
        token_to_symbol: dict[str, str],
        on_tick: Callable[[NormalizedTick], None] | None = None,
        ws_factory: Callable[[SmartWebSocketV2Auth], Any] | None = None,
    ) -> None:
        if not auth.api_key or not auth.client_code or not auth.feed_token or not auth.jwt_token:
            raise ValueError("SmartWebSocketV2Auth requires api_key, client_code, feed_token, and jwt_token")
        if not auth.read_only:
            raise ValueError("SmartWebSocketV2ReadOnlyFeed only permits read_only=True")
        self.auth = auth
        self.token_to_symbol = {str(k): str(v).upper() for k, v in token_to_symbol.items()}
        self._candles = CandleBuilder(interval_minutes=1)
        self._on_tick = on_tick
        self._ws_factory = ws_factory
        self._lock = threading.Lock()
        self.connected: bool = False
        self.subscribed_tokens: set[str] = set()
        self.latest_ticks: dict[str, NormalizedTick] = {}
        self.bars: dict[str, LiveCandleBar] = defaultdict(lambda: None)  # type: ignore[arg-type]
        self._bars_map: dict[str, LiveCandleBar] = {}
        self._ws_client: Any = None

    def connect(self) -> bool:
        if self._ws_factory is not None:
            self._ws_client = self._ws_factory(self.auth)
            if hasattr(self._ws_client, "connect"):
                self._ws_client.connect()
        self.connected = True
        return self.connected

    def disconnect(self) -> None:
        if self._ws_client is not None and hasattr(self._ws_client, "close_connection"):
            self._ws_client.close_connection()
        self.connected = False

    def subscribe_tokens(self, tokens: list[str] | tuple[str, ...], mode: int = 1) -> list[str]:
        clean_tokens = [str(t) for t in tokens]
        with self._lock:
            self.subscribed_tokens.update(clean_tokens)
        if self._ws_client is not None and hasattr(self._ws_client, "subscribe"):
            self._ws_client.subscribe("paper-read-only-corr", mode, [{"exchangeType": 1, "tokens": clean_tokens}])
        return clean_tokens

    @staticmethod
    def parse_packet(raw_packet: dict[str, Any], token_to_symbol: dict[str, str]) -> NormalizedTick | None:
        token = str(raw_packet.get("token") or raw_packet.get("exchange_token") or "").strip()
        if not token:
            return None
        sym = token_to_symbol.get(token) or str(raw_packet.get("symbol") or "").strip().upper()
        if not sym:
            return None

        # Unit rule: explicit "ltp_in_paise" wins. Otherwise JSON integers are paise (SmartAPI WebSocket V2
        # convention, e.g. 134500 -> 1345.00) and strings, floats and Decimals are rupees.
        # ASSUMPTION: verify this against a recorded live packet before relying on it.
        raw_ltp = raw_packet.get("last_traded_price", raw_packet.get("ltp"))
        if raw_ltp is None:
            return None
        explicit = raw_packet.get("ltp_in_paise")
        if explicit is None:
            in_paise = isinstance(raw_ltp, int) and not isinstance(raw_ltp, bool)
        else:
            in_paise = bool(explicit)
        ltp_dec = Decimal(str(raw_ltp))
        if in_paise:
            ltp_dec = (ltp_dec / Decimal("100")).quantize(Decimal("0.01"))

        vol = int(raw_packet.get("volume_trade_for_the_day", raw_packet.get("volume", 0)) or 0)
        ts_raw = raw_packet.get("timestamp_ist") or raw_packet.get("exchange_timestamp_iso")
        if isinstance(ts_raw, datetime):
            ts = ts_raw.astimezone(IST) if ts_raw.tzinfo else ts_raw.replace(tzinfo=IST)
        elif isinstance(ts_raw, str) and ts_raw:
            ts = datetime.fromisoformat(ts_raw)
            ts = ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=IST)
        else:
            ts = datetime.now(IST)

        return NormalizedTick(
            symbol=sym,
            token=token,
            ltp=ltp_dec,
            volume=vol,
            timestamp_ist=ts,
            mode=int(raw_packet.get("subscription_mode", 1) or 1),
        )

    def ingest_packet(self, raw_packet: dict[str, Any]) -> NormalizedTick | None:
        tick = self.parse_packet(raw_packet, self.token_to_symbol)
        if tick is None:
            return None
        with self._lock:
            status = self._candles.add_tick(
                symbol=tick.symbol,
                token=tick.token,
                ltp=tick.ltp,
                cumulative_volume=tick.volume,
                ts=tick.timestamp_ist,
            )
            if status != "ACCEPTED":
                return None
            self.latest_ticks[tick.symbol] = tick
        if self._on_tick is not None:
            self._on_tick(tick)
        return tick

    def get_bar(self, symbol: str) -> LiveCandleBar | None:
        """The in-progress candle for the symbol, or None."""
        with self._lock:
            cur = self._candles.current(symbol)
        if cur is None:
            return None
        return LiveCandleBar(
            symbol=cur.symbol,
            token=cur.token,
            open_price=cur.open,
            high_price=cur.high,
            low_price=cur.low,
            close_price=cur.close,
            volume=cur.volume,
            tick_count=cur.tick_count,
            start_ts=cur.start,
            last_ts=cur.last_ts,
        )

    def get_closed_bars(self, symbol: str) -> list:
        """Completed candles for the symbol, oldest first."""
        with self._lock:
            return self._candles.closed(symbol)
