from __future__ import annotations

from contextlib import closing
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

TWOPLACES = Decimal("0.01")

CREATE_TIER_OUTCOMES_SQL = """
CREATE TABLE IF NOT EXISTS paper_trade_tier_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    side TEXT NOT NULL,
    tier_label TEXT NOT NULL,
    rr_multiple TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    stop_price TEXT NOT NULL,
    target_price TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    gross_pnl TEXT NOT NULL,
    estimated_charges TEXT NOT NULL,
    net_pnl TEXT NOT NULL,
    outcome_status TEXT NOT NULL,
    recorded_at_utc TEXT NOT NULL,
    UNIQUE(trade_id, tier_label)
);
"""


def _q(val: Decimal) -> Decimal:
    return val.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class TierOutcomeRecord:
    trade_id: str
    symbol: str
    strategy_id: str
    side: str
    tier_label: str
    rr_multiple: Decimal
    entry_price: Decimal
    stop_price: Decimal
    target_price: Decimal
    quantity: int
    gross_pnl: Decimal
    estimated_charges: Decimal
    net_pnl: Decimal
    outcome_status: str = "PENDING"


def build_tier_outcome_rows(
    *,
    trade_id: str,
    symbol: str,
    strategy_id: str,
    side: str,
    entry_price: Decimal,
    stop_price: Decimal,
    quantity: int,
    estimated_charges: Decimal,
    rr_multiples: tuple[Decimal, ...] = (
        Decimal("2"),
        Decimal("3"),
        Decimal("4"),
        Decimal("5"),
        Decimal("6"),
        Decimal("7"),
    ),
) -> list[TierOutcomeRecord]:
    s = side.upper()
    if s not in {"LONG", "SHORT", "BUY", "SELL"}:
        raise ValueError(f"Unsupported side: {side}")
    is_long = s in {"LONG", "BUY"}
    risk_per_share = abs(entry_price - stop_price)
    if risk_per_share <= Decimal("0") or quantity <= 0:
        raise ValueError("Invalid stop distance or quantity")

    q_dec = Decimal(quantity)
    out: list[TierOutcomeRecord] = []
    for rr in rr_multiples:
        reward = risk_per_share * rr
        if is_long:
            target = _q(entry_price + reward)
            gross = _q((target - entry_price) * q_dec)
        else:
            target = _q(entry_price - reward)
            gross = _q((entry_price - target) * q_dec)
        est_c = _q(estimated_charges)
        net = _q(gross - est_c)
        out.append(
            TierOutcomeRecord(
                trade_id=trade_id,
                symbol=symbol.upper(),
                strategy_id=strategy_id,
                side=s,
                tier_label=f"1:{rr}",
                rr_multiple=rr,
                entry_price=_q(entry_price),
                stop_price=_q(stop_price),
                target_price=target,
                quantity=quantity,
                gross_pnl=gross,
                estimated_charges=est_c,
                net_pnl=net,
            )
        )
    return out


class TierOutcomeLogger:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            conn.execute(CREATE_TIER_OUTCOMES_SQL)
            conn.commit()

    def log_rows(self, rows: list[TierOutcomeRecord]) -> int:
        now_iso = datetime.now(timezone.utc).isoformat()
        inserted = 0
        with closing(self._connect()) as conn:
            for r in rows:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO paper_trade_tier_outcomes (
                        trade_id, symbol, strategy_id, side, tier_label, rr_multiple,
                        entry_price, stop_price, target_price, quantity,
                        gross_pnl, estimated_charges, net_pnl, outcome_status, recorded_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r.trade_id,
                        r.symbol,
                        r.strategy_id,
                        r.side,
                        r.tier_label,
                        str(r.rr_multiple),
                        str(r.entry_price),
                        str(r.stop_price),
                        str(r.target_price),
                        r.quantity,
                        str(r.gross_pnl),
                        str(r.estimated_charges),
                        str(r.net_pnl),
                        r.outcome_status,
                        now_iso,
                    ),
                )
                inserted += cur.rowcount
            conn.commit()
        return inserted
