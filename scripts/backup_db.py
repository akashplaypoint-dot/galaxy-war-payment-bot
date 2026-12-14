#!/usr/bin/env python3
"""Create a permission-restricted, integrity-checked SQLite backup."""

import argparse
import hashlib
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")


def main() -> None:
    default_db = os.getenv("DATABASE_PATH", "data/galaxy_war.sqlite3")
    default_backup_dir = PROJECT_ROOT.parent / "backups"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=default_db, help="SQLite database path")
    parser.add_argument("--backup-dir", default=str(default_backup_dir), help="Private backup directory")
    args = parser.parse_args()

    source = Path(args.database)
    if not source.is_absolute():
        source = PROJECT_ROOT / source
    source = source.resolve()
    if not source.is_file():
        raise SystemExit(f"Database file does not exist: {source}")

    backup_dir = Path(args.backup_dir).resolve()
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(backup_dir, 0o700)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = backup_dir / f"galaxy_war_{timestamp}.sqlite3"
    temporary = destination.with_suffix(".sqlite3.tmp")

    source_conn = sqlite3.connect(source, timeout=30)
    target_conn = sqlite3.connect(temporary)
    try:
        source_conn.execute("PRAGMA busy_timeout=30000")
        source_conn.backup(target_conn)
        result = target_conn.execute("PRAGMA integrity_check").fetchone()[0]
        target_conn.close()
        target_conn = None
        if result != "ok":
            raise RuntimeError(f"SQLite backup integrity check failed: {result}")
        os.chmod(temporary, 0o600)
        temporary.replace(destination)
    except Exception:
        if target_conn is not None:
            target_conn.close()
        temporary.unlink(missing_ok=True)
        raise
    finally:
        source_conn.close()

    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    print(f"Backup created: {destination}")
    print(f"SHA-256: {digest}")
    print("The backup contains financial and payout data; keep it private and copy it off-host securely.")


if __name__ == "__main__":
    main()
