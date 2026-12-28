from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")
Q2 = Decimal("0.01")


def D(val: float | int | str | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Q2, rounding=ROUND_HALF_UP)


@dataclass
class PaperTradePosition:
    trade_id: str
    symbol: str
    strategy_id: str
    bucket: str
    side: str
    quantity: int
    entry_price: Decimal
    stop_loss: Decimal
    target_1r2: Decimal
    target_1r3: Decimal
    target_1r4: Decimal
    opened_at_ist: str
    is_expiry_day: bool = False
    scaled_1r2: bool = False
    closed: bool = False
    mode: str = "PAPER_ONLY"


@dataclass
class SquareOffEvent:
    trade_id: str
    symbol: str
    strategy_id: str
    bucket: str
    side: str
    closed_qty: int
    remaining_qty: int
    entry_price: Decimal
    exit_price: Decimal
    gross_pnl_inr: Decimal
    reason: str
    closed_at_ist: str
    partial: bool = False
    mode: str = "PAPER_ONLY"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "event": "PARTIAL_SQUAREOFF" if self.partial else "FULL_SQUAREOFF",
            "trade_id": self.trade_id,
            "symbol": self.symbol,
            "strategy_id": self.strategy_id,
            "bucket": self.bucket,
            "side": self.side,
            "closed_qty": self.closed_qty,
            "remaining_qty": self.remaining_qty,
            "entry_price": str(self.entry_price),
            "exit_price": str(self.exit_price),
            "gross_pnl_inr": str(self.gross_pnl_inr),
            "exit_reason": self.reason,
            "closed_at_ist": self.closed_at_ist,
            "partial": self.partial,
        }


class TradeSquareOffExecutor:
    def __init__(
        self,
        *,
        desk: Any,
        notifier: TelegramPaperNotifier | None = None,
        intraday_cutoff: time = time(15, 20),
        expiry_cutoff: time = time(15, 15),
        partial_close_at_1r2: bool = False,
    ) -> None:
        self.desk = desk
        self.notifier = notifier or TelegramPaperNotifier()
        self.intraday_cutoff = intraday_cutoff
        self.expiry_cutoff = expiry_cutoff
        self.partial_close_at_1r2 = partial_close_at_1r2
        self.execution_log: list[dict[str, Any]] = []
        self._settled_trade_ids: set[str] = set()

    def _is_bullish_pos(self, side: str) -> bool:
        return side.upper() in ("LONG", "CE")

    def _is_bearish_pos(self, side: str) -> bool:
        return side.upper() in ("SHORT", "PE")

    def _is_opposite_screener_signal(self, pos_side: str, sig_side: str) -> bool:
        p = pos_side.upper()
        s = sig_side.upper()
        if p in ("LONG", "CE") and s in ("SHORT", "PE"):
            return True
        if p in ("SHORT", "PE") and s in ("LONG", "CE"):
            return True
        return False

    def _calc_gross_pnl(self, side: str, qty: int, entry: Decimal, exit_px: Decimal) -> Decimal:
        if side.upper() == "SHORT":
            raw = (entry - exit_px) * Decimal(qty)
        else:
            raw = (exit_px - entry) * Decimal(qty)
        return raw.quantize(Q2, rounding=ROUND_HALF_UP)

    def _decide_squareoff_reason(
        self,
        *,
        pos: PaperTradePosition,
        ltp: Decimal,
        vwap: Decimal | None,
        ema21: Decimal | None,
        adx14: Decimal | None,
        screener_match: dict[str, Any] | None,
        cur_time: time,
    ) -> tuple[str | None, bool]:
        if pos.bucket.upper() in ("INTRADAY", "OPTION"):
            cutoff = self.expiry_cutoff if pos.is_expiry_day else self.intraday_cutoff
            if cur_time >= cutoff:
                return ("EXPIRY_CUTOFF_SQUAREOFF" if pos.is_expiry_day else "INTRADAY_CUTOFF_SQUAREOFF"), False

        if screener_match is not None:
            sig_side = str(screener_match.get("side", ""))
            if self._is_opposite_screener_signal(pos.side, sig_side):
                return "SCREENER_OPPOSITE_SIGNAL", False

        if pos.side.upper() == "SHORT":
            if ltp >= pos.stop_loss:
                return "STOP_LOSS_HIT", False
            if ltp <= pos.target_1r4:
                return "TARGET_1R4_HIT", False
            if ltp <= pos.target_1r3:
                return "TARGET_1R3_HIT", False
            if ltp <= pos.target_1r2:
                if self.partial_close_at_1r2 and not pos.scaled_1r2 and pos.quantity > 1:
                    return "PARTIAL_TARGET_1R2", True
                return "TARGET_1R2_HIT", False
        else:
            if ltp <= pos.stop_loss:
                return "STOP_LOSS_HIT", False
            if ltp >= pos.target_1r4:
                return "TARGET_1R4_HIT", False
            if ltp >= pos.target_1r3:
                return "TARGET_1R3_HIT", False
            if ltp >= pos.target_1r2:
                if self.partial_close_at_1r2 and not pos.scaled_1r2 and pos.quantity > 1:
                    return "PARTIAL_TARGET_1R2", True
                return "TARGET_1R2_HIT", False

        if pos.bucket.upper() == "INTRADAY":
            if self._is_bullish_pos(pos.side):
                if vwap is not None and ltp < vwap:
                    return "VWAP_BREAKDOWN", False
                if ema21 is not None and ltp < ema21 and screener_match is None:
                    return "EMA21_TREND_LOSS", False
            elif self._is_bearish_pos(pos.side):
                if vwap is not None and ltp > vwap:
                    return "VWAP_RECLAIM_EXIT", False
                if ema21 is not None and ltp > ema21 and screener_match is None:
                    return "EMA21_TREND_LOSS", False

        if adx14 is not None and adx14 < Decimal("15.00") and screener_match is None and pos.bucket.upper() == "INTRADAY":
            return "TREND_EXHAUSTION_ADX", False

        return None, False

    def close_single_position(
        self,
        *,
        positions: dict[str, PaperTradePosition],
        pos: PaperTradePosition,
        exit_price: Decimal,
        reason: str,
        now_ist: datetime,
        is_partial: bool = False,
        notify_telegram: bool = True,
    ) -> SquareOffEvent:
        sym = pos.symbol
        if is_partial and pos.quantity > 1:
            close_qty = max(1, pos.quantity // 2)
            rem_qty = max(0, pos.quantity - close_qty)
            pos.quantity = rem_qty
            pos.scaled_1r2 = True
            pos.stop_loss = pos.entry_price
            if rem_qty == 0:
                pos.closed = True
                positions.pop(sym, None)
                self._settled_trade_ids.add(pos.trade_id)
        else:
            close_qty = pos.quantity
            rem_qty = 0
            pos.quantity = 0
            pos.closed = True
            positions.pop(sym, None)
            self._settled_trade_ids.add(pos.trade_id)

        gross_pnl = self._calc_gross_pnl(pos.side, close_qty, pos.entry_price, exit_price)
        ev = SquareOffEvent(
            trade_id=pos.trade_id,
            symbol=pos.symbol,
            strategy_id=pos.strategy_id,
            bucket=pos.bucket,
            side=pos.side,
            closed_qty=close_qty,
            remaining_qty=rem_qty,
            entry_price=pos.entry_price,
            exit_price=exit_price,
            gross_pnl_inr=gross_pnl,
            reason=reason,
            closed_at_ist=now_ist.isoformat(),
            partial=is_partial and rem_qty > 0,
        )
        ev_dict = ev.to_dict()
        self.execution_log.append(ev_dict)

        if notify_telegram and self.notifier.enabled:
            tag = "PARTIAL SQUARE-OFF" if ev.partial else "AUTO SQUARE-OFF"
            self.notifier.send_markdown(
                f"*[PAPER_ONLY] {tag} — `{ev.reason}`*\n"
                f"*Trade:* `{ev.trade_id}` (*{ev.symbol}* `{ev.side}` | `{ev.bucket}`)\n"
                f"*Qty Closed:* `{ev.closed_qty}` (Rem: `{ev.remaining_qty}`) @ `₹{ev.exit_price}` "
                f"(Entry `₹{ev.entry_price}`)\n"
                f"*Gross P&L:* `₹{ev.gross_pnl_inr}`"
            )
        return ev

    def execute_squareoffs(
        self,
        *,
        positions: dict[str, PaperTradePosition],
        market_ticks: dict[str, dict[str, Any]],
        screener_candidates: list[dict[str, Any]] | None = None,
        now_ist: datetime | None = None,
        notify_telegram: bool = True,
    ) -> list[SquareOffEvent]:
        now = now_ist or datetime.now(IST)
        cur_time = now.time()

        cand_by_sym: dict[str, dict[str, Any]] = {}
        for c in screener_candidates or []:
            sym = str(c.get("symbol", "")).strip().upper()
            if sym and sym not in cand_by_sym:
                cand_by_sym[sym] = c

        events: list[SquareOffEvent] = []
        for sym in list(positions.keys()):
            pos = positions[sym]
            if pos.closed or pos.quantity <= 0 or pos.trade_id in self._settled_trade_ids:
                continue

            tick = market_ticks.get(sym.upper()) or {}
            raw_ltp = tick.get("ltp") if tick.get("ltp") is not None else tick.get("close")
            if raw_ltp is None:
                continue

            ltp = D(raw_ltp)
            vwap = D(tick["vwap"]) if tick.get("vwap") is not None else None
            ema21 = D(tick["ema21"]) if tick.get("ema21") is not None else None
            adx14 = D(tick["adx14"]) if tick.get("adx14") is not None else None

            reason, is_partial = self._decide_squareoff_reason(
                pos=pos,
                ltp=ltp,
                vwap=vwap,
                ema21=ema21,
                adx14=adx14,
                screener_match=cand_by_sym.get(sym.upper()),
                cur_time=cur_time,
            )
            if reason is None:
                continue

            events.append(
                self.close_single_position(
                    positions=positions,
                    pos=pos,
                    exit_price=ltp,
                    reason=reason,
                    now_ist=now,
                    is_partial=is_partial,
                    notify_telegram=notify_telegram,
                )
            )

        return events
