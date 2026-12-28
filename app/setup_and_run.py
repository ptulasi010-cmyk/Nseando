from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

from database import backup_sqlite_db, restore_sqlite_db
from guardrail_audit import audit_codebase_guardrails

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
DATA_DIR = ROOT / "data"
BACKUP_DIR = ROOT / "backups"
DEFAULT_DB = DATA_DIR / "nifty200_paper_v7.db"
PID_FILE = DATA_DIR / "v7_server.pid"
ENV_FILE = ROOT / ".env"


def check_python_312(*, strict: bool = True) -> tuple[bool, str]:
    ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    ok = sys.version_info[:2] == (3, 12)
    if not ok and strict:
        raise RuntimeError(
            f"Python 3.12 is required for NIFTY 200 Paper Trader v7.0 (detected {ver}). "
            "Install Python 3.12 from python.org or winget install Python.Python.3.12."
        )
    return ok, ver


def venv_python() -> Path:
    return VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_env_file() -> dict[str, str]:
    if not ENV_FILE.exists():
        secret = secrets.token_hex(24)
        ENV_FILE.write_text(
            f"PAPER_ONLY=true\n"
            f"PAPER_WEBHOOK_SECRET={secret}\n"
            f"PAPER_ADMIN_TOKEN={secrets.token_hex(24)}\n"
            f"DATABASE_URL=sqlite:///{DEFAULT_DB.as_posix()}\n"
            f"INITIAL_CAPITAL=10000000.00\n"
            f"BASE_RISK_PER_TRADE_PCT=1.0\n",
            encoding="utf-8",
        )
    cfg: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip()
        os.environ.setdefault(k.strip(), v.strip())
    return cfg


def validate_configuration() -> dict[str, str]:
    cfg = ensure_env_file()
    paper_only = os.environ.get("PAPER_ONLY", cfg.get("PAPER_ONLY", "true")).lower()
    if paper_only != "true":
        raise RuntimeError("FATAL: PAPER_ONLY must be 'true'. Live order execution is prohibited.")
    secret = os.environ.get("PAPER_WEBHOOK_SECRET", cfg.get("PAPER_WEBHOOK_SECRET", ""))
    if len(secret) < 12:
        raise RuntimeError("FATAL: PAPER_WEBHOOK_SECRET must be at least 12 characters.")
    issues = audit_codebase_guardrails(ROOT)
    if issues:
        raise RuntimeError(f"FATAL: Guardrail audit failed: {issues}")
    return {
        "paper_only": paper_only,
        "database_url": os.environ.get("DATABASE_URL", cfg.get("DATABASE_URL", f"sqlite:///{DEFAULT_DB.as_posix()}")),
        "initial_capital_inr": os.environ.get("INITIAL_CAPITAL", os.environ.get("INITIAL_CAPITAL_INR", cfg.get("INITIAL_CAPITAL", cfg.get("INITIAL_CAPITAL_INR", "10000000.00")))),
        "max_risk_per_trade_pct": os.environ.get("BASE_RISK_PER_TRADE_PCT", os.environ.get("MAX_RISK_PER_TRADE_PCT", cfg.get("BASE_RISK_PER_TRADE_PCT", cfg.get("MAX_RISK_PER_TRADE_PCT", "1.0")))),
        "guardrail_issues": "0",
    }


def init_sqlite_wal(db_path: Path = DEFAULT_DB) -> str:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        mode = conn.execute("PRAGMA journal_mode=WAL;").fetchone()[0]
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.commit()
        return str(mode)
    finally:
        conn.close()


def install_environment() -> None:
    if not VENV_DIR.exists():
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True)
    py = str(venv_python())
    req = ROOT / "requirements.txt"
    if req.exists():
        subprocess.run([py, "-m", "pip", "install", "--upgrade", "pip"], check=True)
        subprocess.run([py, "-m", "pip", "install", "-r", str(req)], check=True)
    init_sqlite_wal(DEFAULT_DB)


def run_tests() -> int:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["PAPER_ONLY"] = "true"
    env.setdefault("PAPER_WEBHOOK_SECRET", "v7_launcher_test_secret_987654")
    py = str(venv_python()) if venv_python().exists() else sys.executable
    failures = 0
    for tf in sorted((ROOT / "tests").glob("test_*.py")):
        rc = subprocess.call([py, str(tf.relative_to(ROOT))], cwd=str(ROOT), env=env)
        if rc != 0:
            failures += 1
    return 1 if failures else 0


def stop_server() -> None:
    if not PID_FILE.exists():
        return
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        os.kill(pid, signal.SIGTERM)
    except (ValueError, ProcessLookupError, OSError):
        pass
    finally:
        PID_FILE.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NIFTY 200 Paper Trader v7.0 Windows 11 Launcher")
    parser.add_argument(
        "action",
        choices=[
            "install",
            "start",
            "stop",
            "test",
            "backup",
            "restore",
            "validate-config",
            "upgrade",
            "rollback",
        ],
        default="validate-config",
        nargs="?",
    )
    parser.add_argument("--backup-file", type=Path, default=None)
    parser.add_argument("--allow-non-312", action="store_true")
    args = parser.parse_args(argv)

    check_python_312(strict=not args.allow_non_312)
    cfg = validate_configuration()

    if args.action == "validate-config":
        mode = init_sqlite_wal(DEFAULT_DB)
        cfg["sqlite_journal_mode"] = mode
        print(json.dumps(cfg, indent=2))
        return 0

    if args.action == "install":
        install_environment()
        print("[OK] v7.0 installation and SQLite WAL setup completed.")
        return 0

    if args.action == "test":
        init_sqlite_wal(DEFAULT_DB)
        return run_tests()

    if args.action == "backup":
        init_sqlite_wal(DEFAULT_DB)
        out = backup_sqlite_db(DEFAULT_DB, BACKUP_DIR)
        print(f"[OK] Backup saved: {out}")
        return 0

    if args.action == "restore":
        if args.backup_file is None:
            raise RuntimeError("--backup-file is required for restore")
        out = restore_sqlite_db(args.backup_file, DEFAULT_DB)
        print(f"[OK] Database restored: {out}")
        return 0

    if args.action == "stop":
        stop_server()
        print("[OK] Server stopped.")
        return 0

    if args.action in {"upgrade", "rollback"}:
        init_sqlite_wal(DEFAULT_DB)
        out = backup_sqlite_db(DEFAULT_DB, BACKUP_DIR)
        print(f"[OK] Pre-{args.action} snapshot created: {out}")
        return 0

    # start
    init_sqlite_wal(DEFAULT_DB)
    py = str(venv_python()) if venv_python().exists() else sys.executable
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.Popen(
        [py, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=str(ROOT),
        env=env,
    )
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    return proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
