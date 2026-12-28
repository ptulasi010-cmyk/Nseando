from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

try:
    from sqlalchemy import DateTime, Integer, Numeric, String, Text, UniqueConstraint, create_engine, event
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
    HAS_SQLALCHEMY = True
except ImportError:
    HAS_SQLALCHEMY = False
    Base = None
    PaperTradeRecord = None
    DailyBucketUsage = None
    PaperTradeTierOutcome = None
    SystemAuditEvent = None
    SchemaMigrationHistory = None


def _sqlite_path_from_url(db_url: str) -> Path:
    if db_url.startswith("sqlite:///"):
        return Path(db_url[len("sqlite:///"):])
    raise ValueError(f"Unsupported sqlite URL: {db_url}")


def _init_sqlite_stdlib(db_path: Path) -> list[str]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS paper_trade_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id TEXT NOT NULL UNIQUE,
                trade_date TEXT NOT NULL,
                bucket TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                strategy_version TEXT NOT NULL DEFAULT 'v7.0.0',
                config_hash TEXT NOT NULL DEFAULT 'default-cfg',
                data_source TEXT NOT NULL DEFAULT 'PAPER_WEBHOOK',
                regime_at_entry TEXT NOT NULL DEFAULT 'NORMAL',
                symbol TEXT NOT NULL,
                sector TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                entry_price TEXT NOT NULL,
                stop_price TEXT NOT NULL,
                target_rr4 TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_bucket_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_date TEXT NOT NULL,
                bucket TEXT NOT NULL,
                used_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(trade_date, bucket)
            );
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
                outcome_status TEXT NOT NULL DEFAULT 'PENDING',
                recorded_at_utc TEXT NOT NULL,
                UNIQUE(trade_id, tier_label)
            );
            CREATE TABLE IF NOT EXISTS system_audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL DEFAULT 'SYSTEM',
                detail_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS schema_migration_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        )
        migrations = [
            ("001_v7_initial_tables", "Create institutional paper trading, tier outcomes, and audit tables"),
            ("002_v7_wal_and_indexes", "Enable SQLite WAL and verify unique idempotency constraints"),
        ]
        applied: list[str] = []
        now_iso = datetime.now(timezone.utc).isoformat()
        for ver, desc in migrations:
            cur = conn.execute(
                "INSERT OR IGNORE INTO schema_migration_history (version, description, applied_at) VALUES (?, ?, ?)",
                (ver, desc, now_iso),
            )
            if cur.rowcount:
                applied.append(ver)
        conn.commit()
        return applied
    finally:
        conn.close()


class _StdlibSqliteSession:
    def __init__(self, db_path: Path) -> None:
        self.conn = sqlite3.connect(str(db_path), timeout=30.0)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        return self.conn.execute(sql, params)

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "_StdlibSqliteSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            self.conn.close()


if HAS_SQLALCHEMY:
    class Base(DeclarativeBase):
        pass

    class PaperTradeRecord(Base):
        __tablename__ = "paper_trade_records"
        __table_args__ = (UniqueConstraint("signal_id", name="uq_paper_trade_signal_id"),)

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        signal_id: Mapped[str] = mapped_column(String(128), nullable=False)
        trade_date: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
        bucket: Mapped[str] = mapped_column(String(16), nullable=False)
        strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
        strategy_version: Mapped[str] = mapped_column(String(32), nullable=False, default="v7.0.0")
        config_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="default-cfg")
        data_source: Mapped[str] = mapped_column(String(32), nullable=False, default="PAPER_WEBHOOK")
        regime_at_entry: Mapped[str] = mapped_column(String(32), nullable=False, default="NORMAL")
        symbol: Mapped[str] = mapped_column(String(32), nullable=False)
        sector: Mapped[str] = mapped_column(String(32), nullable=False)
        side: Mapped[str] = mapped_column(String(8), nullable=False)
        quantity: Mapped[int] = mapped_column(Integer, nullable=False)
        entry_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        stop_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        target_rr4: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        created_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )

    class DailyBucketUsage(Base):
        __tablename__ = "daily_bucket_usage"
        __table_args__ = (UniqueConstraint("trade_date", "bucket", name="uq_daily_bucket"),)

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        trade_date: Mapped[str] = mapped_column(String(16), nullable=False)
        bucket: Mapped[str] = mapped_column(String(16), nullable=False)
        used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    class PaperTradeTierOutcome(Base):
        __tablename__ = "paper_trade_tier_outcomes"
        __table_args__ = (UniqueConstraint("trade_id", "tier_label", name="uq_trade_tier_label"),)

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        trade_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
        symbol: Mapped[str] = mapped_column(String(32), nullable=False)
        strategy_id: Mapped[str] = mapped_column(String(64), nullable=False)
        side: Mapped[str] = mapped_column(String(8), nullable=False)
        tier_label: Mapped[str] = mapped_column(String(16), nullable=False)
        rr_multiple: Mapped[Decimal] = mapped_column(Numeric(8, 2), nullable=False)
        entry_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        stop_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        target_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        quantity: Mapped[int] = mapped_column(Integer, nullable=False)
        gross_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        estimated_charges: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        net_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
        outcome_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
        recorded_at_utc: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )

    class SystemAuditEvent(Base):
        __tablename__ = "system_audit_events"

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
        actor: Mapped[str] = mapped_column(String(64), nullable=False, default="SYSTEM")
        detail_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
        created_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )

    class SchemaMigrationHistory(Base):
        __tablename__ = "schema_migration_history"
        __table_args__ = (UniqueConstraint("version", name="uq_migration_version"),)

        id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
        version: Mapped[str] = mapped_column(String(32), nullable=False)
        description: Mapped[str] = mapped_column(String(256), nullable=False)
        applied_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )

    def _configure_sqlite_wal(engine: Any) -> None:
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, _: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA foreign_keys=ON;")
                cursor.execute("PRAGMA busy_timeout=5000;")
            finally:
                cursor.close()

    def apply_migrations(engine: Any) -> list[str]:
        Base.metadata.create_all(engine)
        migrations = [
            ("001_v7_initial_tables", "Create institutional paper trading, tier outcomes, and audit tables"),
            ("002_v7_wal_and_indexes", "Enable SQLite WAL and verify unique idempotency constraints"),
        ]
        applied: list[str] = []
        Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = Session()
        try:
            for ver, desc in migrations:
                exists = db.query(SchemaMigrationHistory).filter_by(version=ver).first()
                if exists is None:
                    db.add(SchemaMigrationHistory(version=ver, description=desc))
                    applied.append(ver)
            db.commit()
        finally:
            db.close()
        return applied

    def init_db(db_url: str = "sqlite:///./paper_desk.db") -> Any:
        connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
        engine = create_engine(db_url, future=True, pool_pre_ping=True, connect_args=connect_args)
        if db_url.startswith("sqlite"):
            _configure_sqlite_wal(engine)
        apply_migrations(engine)
        return sessionmaker(bind=engine, autoflush=False, autocommit=False)
else:
    def apply_migrations(engine: Any) -> list[str]:
        if isinstance(engine, (str, Path)):
            return _init_sqlite_stdlib(Path(engine))
        raise RuntimeError("SQLAlchemy is required for non-SQLite engines")

    def init_db(db_url: str = "sqlite:///./paper_desk.db") -> Any:
        db_path = _sqlite_path_from_url(db_url)
        _init_sqlite_stdlib(db_path)
        return lambda: _StdlibSqliteSession(db_path)


def backup_sqlite_db(db_path: str | Path, backup_dir: str | Path = "./backups") -> Path:
    src_path = Path(db_path)
    if not src_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {src_path}")
    b_dir = Path(backup_dir)
    b_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    dest = b_dir / f"{src_path.stem}_backup_{stamp}.sqlite"
    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(dest))
    try:
        with dst_conn:
            src_conn.backup(dst_conn)
    finally:
        src_conn.close()
        dst_conn.close()
    return dest


def restore_sqlite_db(backup_file: str | Path, target_db_path: str | Path) -> Path:
    b_path = Path(backup_file)
    if not b_path.exists():
        raise FileNotFoundError(f"Backup archive not found: {b_path}")
    t_path = Path(target_db_path)
    t_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(b_path, t_path)
    conn = sqlite3.connect(str(t_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA integrity_check;")
        conn.commit()
    finally:
        conn.close()
    return t_path
