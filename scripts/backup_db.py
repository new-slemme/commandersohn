#!/usr/bin/env python3
"""WAL-safe, rotated backup for commander.db.

The old cron did a plain ``cp commander.db commander.db.cron_backup`` — which is
UNSAFE now that the DB runs in WAL mode (R11): a bare file copy misses data still
in the ``-wal`` file and can capture a torn write. It also overwrote a single
file, so there was no history.

This uses SQLite's online backup API (equivalent to ``.backup``), which produces
a consistent snapshot across WAL, and keeps dated, rotated copies.

Usage:
    python3 scripts/backup_db.py                 # backs up ./data/commander.db
    COMMANDER_DB_FILE=/data/commander.db python3 scripts/backup_db.py
    BACKUP_KEEP=96 python3 scripts/backup_db.py

Cron (every 30 min), from the repo root:
    */30 * * * * cd /home/slemme/mine/commander-tracker && /usr/bin/python3 scripts/backup_db.py >> data/backups/backup.log 2>&1
"""

import datetime
import os
import sqlite3
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

import db_backup  # noqa: E402

DB_FILE = os.getenv("COMMANDER_DB_FILE", os.path.join(REPO_ROOT, "data", "commander.db"))
BACKUP_KEEP = int(os.getenv("BACKUP_KEEP", "96"))  # e.g. 96 = 48h at 30-min cadence


def main() -> int:
    if not os.path.exists(DB_FILE):
        print(f"[backup] source DB not found: {DB_FILE}", file=sys.stderr)
        return 1

    backups_dir = os.path.join(os.path.dirname(DB_FILE), "backups")
    db_stem = os.path.splitext(os.path.basename(DB_FILE))[0]
    try:
        # legacy_prefix lets pre-2026-11 "commander-<stamp>.db" files age out of this pool.
        dest = db_backup.take_snapshot(
            DB_FILE, backups_dir, f"cron-{db_stem}", BACKUP_KEEP, legacy_prefix=db_stem
        )
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"[backup] FAILED: {exc}", file=sys.stderr)
        return 2

    print(f"[backup] {datetime.datetime.now(datetime.timezone.utc).isoformat()} -> {dest} "
          f"(keep {BACKUP_KEEP})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
