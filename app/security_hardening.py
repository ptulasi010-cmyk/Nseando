"""Rate Limiter, Durable Replay-Protected Webhook Verifier & Secret Validator for Node709."""
from __future__ import annotations

from contextlib import closing
import hashlib
import hmac
from pathlib import Path
import sqlite3
import threading
import time
from collections import deque

_PLACEHOLDER_SECRETS = {
    "changeme",
    "change_me",
    "default",
    "secret",
    "password",
    "replace_me",
    "your_secret_here",
    "tradingview_secret",
    "test",
    "12345678",
}


def validate_strong_secret(secret: str | None, *, min_length: int = 32) -> tuple[bool, str]:
    """Enforce non-empty, non-placeholder secret with minimum entropy length."""
    val = (secret or "").strip()
    if not val:
        return False, "MISSING_SECRET"
    if len(val) < min_length:
        return False, f"SECRET_TOO_SHORT_MIN_{min_length}"
    lower = val.lower()
    if lower in _PLACEHOLDER_SECRETS or any(p in lower for p in ("changeme", "replace_me", "your_secret")):
        return False, "PLACEHOLDER_SECRET_REJECTED"
    if len(set(val)) < 8:
        return False, "LOW_ENTROPY_SECRET"
    return True, "OK"


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter supporting in-memory or durable SQLite WAL storage."""

    def __init__(
        self,
        *,
        max_requests: int = 30,
        window_seconds: float = 60.0,
        db_path: str | Path | None = None,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.db_path = Path(db_path) if db_path is not None else None
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        if self.db_path is not None:
            self._init_db()

    def _init_db(self) -> None:
        assert self.db_path is not None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.db_path), timeout=30.0)) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rate_limit_hits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT NOT NULL,
                    hit_ts REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_rl_key_ts ON rate_limit_hits(key, hit_ts);")
            conn.commit()

    def allow(self, key: str, now_ts: float | None = None) -> bool:
        now = (time.time() if self.db_path is not None else time.monotonic()) if now_ts is None else float(now_ts)
        cutoff = now - self.window_seconds
        with self._lock:
            if self.db_path is not None:
                with closing(sqlite3.connect(str(self.db_path), timeout=30.0)) as conn:
                    conn.execute("DELETE FROM rate_limit_hits WHERE key = ? AND hit_ts <= ?", (key, cutoff))
                    row = conn.execute(
                        "SELECT COUNT(*) FROM rate_limit_hits WHERE key = ? AND hit_ts > ?",
                        (key, cutoff),
                    ).fetchone()
                    count = int(row[0]) if row else 0
                    if count >= self.max_requests:
                        conn.commit()
                        return False
                    conn.execute("INSERT INTO rate_limit_hits(key, hit_ts) VALUES (?, ?)", (key, now))
                    conn.commit()
                    return True

            q = self._hits.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_requests:
                return False
            q.append(now)
            return True


class SeenSignatureCache:
    """Replay cache blocking duplicate HMAC signatures within the skew window.

    Supports optional SQLite WAL backing (`db_path`) so replay protection survives
    process restarts and is shared across worker processes.
    """

    def __init__(self, *, ttl_seconds: int = 300, db_path: str | Path | None = None) -> None:
        self.ttl_seconds = ttl_seconds
        self.db_path = Path(db_path) if db_path is not None else None
        self._seen: dict[str, int] = {}
        self._lock = threading.Lock()
        if self.db_path is not None:
            self._init_db()

    def _init_db(self) -> None:
        assert self.db_path is not None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.db_path), timeout=30.0)) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_webhook_signatures (
                    signature_hex TEXT PRIMARY KEY,
                    seen_epoch INTEGER NOT NULL
                )
                """
            )
            conn.commit()

    def check_and_record(self, signature_hex: str, now_epoch: int) -> bool:
        sig = signature_hex.strip().lower()
        cutoff = now_epoch - self.ttl_seconds
        with self._lock:
            if self.db_path is not None:
                with closing(sqlite3.connect(str(self.db_path), timeout=30.0)) as conn:
                    conn.execute("DELETE FROM seen_webhook_signatures WHERE seen_epoch <= ?", (cutoff,))
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO seen_webhook_signatures(signature_hex, seen_epoch) VALUES (?, ?)",
                        (sig, int(now_epoch)),
                    )
                    conn.commit()
                    return cur.rowcount == 1

            expired = [k for k, ts in self._seen.items() if ts <= cutoff]
            for k in expired:
                del self._seen[k]
            if sig in self._seen:
                return False
            self._seen[sig] = now_epoch
            return True


_DEFAULT_REPLAY_CACHE = SeenSignatureCache(ttl_seconds=300)


def verify_timestamped_webhook_signature(
    *,
    raw_body: bytes,
    secret: str,
    signature_hex: str,
    timestamp_header: str,
    now_epoch: int | None = None,
    max_skew_seconds: int = 300,
    replay_cache: SeenSignatureCache | None = None,
) -> tuple[bool, str]:
    if not secret:
        return False, "MISSING_SECRET"
    if not signature_hex or not signature_hex.strip():
        return False, "MISSING_SIGNATURE"
    try:
        req_ts = int(str(timestamp_header).strip())
    except (ValueError, AttributeError):
        return False, "INVALID_TIMESTAMP"

    current = int(time.time()) if now_epoch is None else int(now_epoch)
    if abs(current - req_ts) > max_skew_seconds:
        return False, "REPLAY_WINDOW_EXPIRED"

    signing_payload = f"{req_ts}.".encode("utf-8") + raw_body
    expected = hmac.new(secret.encode("utf-8"), signing_payload, hashlib.sha256).hexdigest()
    norm_sig = signature_hex.strip().lower()
    if not hmac.compare_digest(expected, norm_sig):
        return False, "INVALID_SIGNATURE"

    cache = _DEFAULT_REPLAY_CACHE if replay_cache is None else replay_cache
    if not cache.check_and_record(norm_sig, current):
        return False, "REPLAY_DETECTED"
    return True, "OK"
