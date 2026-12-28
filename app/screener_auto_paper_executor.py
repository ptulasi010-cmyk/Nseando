from __future__ import annotations

import hmac
import os
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from squareoff_executor import D, PaperTradePosition, Q2, TradeSquareOffExecutor
from telegram_notifier import TelegramPaperNotifier

IST = ZoneInfo("Asia/Kolkata")


class ScreenerAutoPaperExecutor:
    def __init__(
        self,
        *,
        desk: Any,
        notifier: TelegramPaperNotifier | None = None,
        capital_inr: Decimal = Decimal("10000000.00"),
        risk_pct: Decimal = Decimal("0.01"),
        intraday_squareoff_time: time = time(15, 20),
        expiry_squareoff_time: time = time(15, 15),
        partial_close_at_1r2: bool = False,
    ) -> None:
        self.desk = desk
        self.notifier = notifier or TelegramPaperNotifier()
        self.capital_inr = capital_inr
        self.risk_pct = risk_pct
        self.squareoff_engine = TradeSquareOffExecutor(
            desk=desk,
            notifier=self.notifier,
            intraday_cutoff=intraday_squareoff_time,
            expiry_cutoff=expiry_squareoff_time,
            partial_close_at_1r2=partial_close_at_1r2,
        )

        self.open_positions: dict[str, PaperTradePosition] = {}
        self.closed_history: list[dict[str, Any]] = []
        self._seen_entry_keys: set[str] = set()
        self._counter: int = 0

    def _compute_qty(self, entry: Decimal, stop: Decimal) -> int:
        risk_budget = (self.capital_inr * self.risk_pct).quantize(Q2, rounding=ROUND_HALF_UP)
        per_unit_risk = abs(entry - stop)
        if per_unit_risk <= Decimal("0.00"):
            per_unit_risk = max((entry * Decimal("0.01")).quantize(Q2, rounding=ROUND_HALF_UP), Decimal("0.05"))
        qty = int((risk_budget / per_unit_risk).to_integral_value(rounding=ROUND_HALF_UP))
        return max(1, qty)

    def execute_screener_candidates(
        self,
        candidates: list[dict[str, Any]],
        *,
        now_ist: datetime | None = None,
        notify_telegram: bool = True,
    ) -> list[dict[str, Any]]:
        now = now_ist or datetime.now(IST)
        opened_list: list[dict[str, Any]] = []

        for c in candidates:
            sym = str(c.get("symbol", "")).strip().upper()
            strat = str(c.get("strategy") or c.get("strategy_id") or "SCREENER").strip().upper()
            bucket = str(c.get("bucket", "INTRADAY")).strip().upper()
            side = str(c.get("side", "LONG")).strip().upper()
            if not sym:
                continue

            existing = self.open_positions.get(sym)
            if existing is not None and self.squareoff_engine._is_opposite_screener_signal(existing.side, side):
                ltp_now = D(c.get("entry") or c.get("ltp") or existing.entry_price)
                ev = self.squareoff_engine.close_single_position(
                    positions=self.open_positions,
                    pos=existing,
                    exit_price=ltp_now,
                    reason="SCREENER_OPPOSITE_SIGNAL",
                    now_ist=now,
                    notify_telegram=notify_telegram,
                )
                self.closed_history.append(ev.to_dict())

            dedupe_key = f"{now.date().isoformat()}:{sym}:{strat}:{side}"
            if dedupe_key in self._seen_entry_keys or sym in self.open_positions:
                continue

            entry = D(c.get("entry") or c.get("ltp") or "0.00")
            stop = D(c.get("stop_loss") or c.get("stop_price") or "0.00")
            if entry <= Decimal("0.00"):
                continue

            risk_unit = abs(entry - stop) if abs(entry - stop) > Decimal("0.00") else max(
                (entry * Decimal("0.01")).quantize(Q2, rounding=ROUND_HALF_UP), Decimal("0.05")
            )
            if side == "SHORT":
                t2 = D(c.get("target_1r2") or max(Decimal("0.05"), entry - risk_unit * Decimal("2")))
                t3 = D(c.get("target_1r3") or max(Decimal("0.05"), entry - risk_unit * Decimal("3")))
                t4 = D(c.get("target_1r4") or max(Decimal("0.05"), entry - risk_unit * Decimal("4")))
            else:
                t2 = D(c.get("target_1r2") or (entry + risk_unit * Decimal("2")))
                t3 = D(c.get("target_1r3") or (entry + risk_unit * Decimal("3")))
                t4 = D(c.get("target_1r4") or (entry + risk_unit * Decimal("4")))

            qty = self._compute_qty(entry, stop)
            self._counter += 1
            trade_id = f"PPR-{now.strftime('%Y%m%d')}-{self._counter:04d}"

            pos = PaperTradePosition(
                trade_id=trade_id,
                symbol=sym,
                strategy_id=strat,
                bucket=bucket,
                side=side,
                quantity=qty,
                entry_price=entry,
                stop_loss=stop,
                target_1r2=t2,
                target_1r3=t3,
                target_1r4=t4,
                opened_at_ist=now.isoformat(),
                is_expiry_day=bool(c.get("is_expiry_day", False)),
            )
            self.open_positions[sym] = pos
            self._seen_entry_keys.add(dedupe_key)

            rec = {
                "mode": "PAPER_ONLY",
                "event": "AUTO_ENTRY",
                "trade_id": trade_id,
                "symbol": sym,
                "strategy_id": strat,
                "bucket": bucket,
                "side": side,
                "quantity": qty,
                "entry_price": str(entry),
                "stop_loss": str(stop),
                "target_1r2": str(t2),
                "target_1r3": str(t3),
                "target_1r4": str(t4),
                "opened_at_ist": pos.opened_at_ist,
            }
            opened_list.append(rec)

            if notify_telegram and self.notifier.enabled:
                self.notifier.send_markdown(
                    f"*[PAPER_ONLY] AUTO ENTRY (`{trade_id}`)*\n"
                    f"*Symbol:* `{sym}` (`{side}` | `{bucket}`) | *Strategy:* `{strat}`\n"
                    f"*Qty:* `{qty}` @ `₹{entry}` | *SL:* `₹{stop}` | *1:2:* `₹{t2}` | *1:4:* `₹{t4}`"
                )

        return opened_list

    def evaluate_auto_squareoff(
        self,
        *,
        market_ticks: dict[str, dict[str, Any]],
        active_candidates: list[dict[str, Any]] | None = None,
        now_ist: datetime | None = None,
        notify_telegram: bool = True,
    ) -> list[dict[str, Any]]:
        events = self.squareoff_engine.execute_squareoffs(
            positions=self.open_positions,
            market_ticks=market_ticks,
            screener_candidates=active_candidates,
            now_ist=now_ist,
            notify_telegram=notify_telegram,
        )
        dicts = [e.to_dict() for e in events]
        self.closed_history.extend(dicts)
        return dicts

    def force_squareoff_all(
        self,
        *,
        market_ticks: dict[str, dict[str, Any]],
        reason: str = "MANUAL_SQUAREOFF_ALL",
        now_ist: datetime | None = None,
        notify_telegram: bool = True,
    ) -> list[dict[str, Any]]:
        now = now_ist or datetime.now(IST)
        closed_dicts: list[dict[str, Any]] = []
        for sym in list(self.open_positions.keys()):
            pos = self.open_positions[sym]
            tick = market_ticks.get(sym.upper()) or {}
            px = D(tick.get("ltp") or tick.get("close") or pos.entry_price)
            ev = self.squareoff_engine.close_single_position(
                positions=self.open_positions,
                pos=pos,
                exit_price=px,
                reason=reason,
                now_ist=now,
                notify_telegram=notify_telegram,
            )
            d = ev.to_dict()
            self.closed_history.append(d)
            closed_dicts.append(d)
        return closed_dicts

    def process_screener_cycle(
        self,
        *,
        candidates: list[dict[str, Any]],
        market_ticks: dict[str, dict[str, Any]],
        now_ist: datetime | None = None,
        notify_telegram: bool = True,
    ) -> dict[str, Any]:
        now = now_ist or datetime.now(IST)
        closed = self.evaluate_auto_squareoff(
            market_ticks=market_ticks,
            active_candidates=candidates,
            now_ist=now,
            notify_telegram=notify_telegram,
        )
        opened = self.execute_screener_candidates(
            candidates=candidates,
            now_ist=now,
            notify_telegram=notify_telegram,
        )
        return {
            "mode": "PAPER_ONLY",
            "timestamp_ist": now.isoformat(),
            "opened_count": len(opened),
            "squared_off_count": len(closed),
            "open_positions_count": len(self.open_positions),
            "opened": opened,
            "squared_off": closed,
            "open_positions": [
                {k: str(v) if isinstance(v, Decimal) else v for k, v in p.__dict__.items()}
                for p in self.open_positions.values()
            ],
        }


router = APIRouter(prefix="/api/v7/auto-paper", tags=["screener-auto-paper"])
_executor_ref: ScreenerAutoPaperExecutor | None = None


class CycleRequest(BaseModel):
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    market_ticks: dict[str, dict[str, Any]] = Field(default_factory=dict)
    notify_telegram: bool = True


class SquareOffAllRequest(BaseModel):
    market_ticks: dict[str, dict[str, Any]] = Field(default_factory=dict)
    reason: str = "API_FORCE_SQUAREOFF_ALL"
    notify_telegram: bool = True


def bind_executor(executor: ScreenerAutoPaperExecutor) -> None:
    global _executor_ref
    _executor_ref = executor


def _get_executor() -> ScreenerAutoPaperExecutor:
    if _executor_ref is None:
        raise HTTPException(status_code=503, detail="Auto paper executor not bound")
    return _executor_ref


def verify_admin(x_admin_token: str = Header(default="")) -> None:
    expected = os.getenv("PAPER_ADMIN_TOKEN", "")
    if not expected or not hmac.compare_digest(x_admin_token, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/positions", dependencies=[Depends(verify_admin)])
def get_positions() -> dict[str, Any]:
    ex = _get_executor()
    return {
        "mode": "PAPER_ONLY",
        "open_count": len(ex.open_positions),
        "closed_count": len(ex.closed_history),
        "open_positions": [
            {k: str(v) if isinstance(v, Decimal) else v for k, v in p.__dict__.items()}
            for p in ex.open_positions.values()
        ],
        "recent_closed": ex.closed_history[-25:],
    }


@router.post("/cycle", dependencies=[Depends(verify_admin)])
def run_auto_paper_cycle(req: CycleRequest) -> dict[str, Any]:
    ex = _get_executor()
    return ex.process_screener_cycle(
        candidates=req.candidates,
        market_ticks=req.market_ticks,
        notify_telegram=req.notify_telegram,
    )


@router.post("/squareoff-all", dependencies=[Depends(verify_admin)])
def api_squareoff_all(req: SquareOffAllRequest) -> dict[str, Any]:
    ex = _get_executor()
    closed = ex.force_squareoff_all(
        market_ticks=req.market_ticks,
        reason=req.reason,
        notify_telegram=req.notify_telegram,
    )
    return {"mode": "PAPER_ONLY", "squared_off_count": len(closed), "squared_off": closed}
