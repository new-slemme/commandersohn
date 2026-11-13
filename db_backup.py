"""WAL-safe, rotated SQLite snapshots shared by the startup hook and the cron script.

Every writer owns one prefix (e.g. ``cron-commander``, ``startup-commander-test``) and
rotation matches ``<prefix>-YYYYMMDD-HHMMSSZ.db`` exactly, so one writer can never
prune another's snapshots in the shared backups directory.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from datetime import datetime, timezone

STAMP_FORMAT = "%Y%m%d-%H%M%SZ"
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def matches_prefix(filename: str, prefix: str) -> bool:
    return re.fullmatch(re.escape(prefix) + r"-\d{8}-\d{6}Z\.db", filename) is not None


def _snapshots(backups_dir: str, prefixes: tuple[str, ...]) -> list[str]:
    return [
        os.path.join(backups_dir, f)
        for f in os.listdir(backups_dir)
        if any(matches_prefix(f, p) for p in prefixes)
    ]


def newest_snapshot_age(backups_dir: str, prefix: str) -> float | None:
    if not os.path.isdir(backups_dir):
        return None
    ages = [time.time() - os.path.getmtime(p) for p in _snapshots(backups_dir, (prefix,))]
    return min(ages, default=None)


def _remove_snapshot(path: str) -> None:
    for candidate in (path, *(path + s for s in SIDECAR_SUFFIXES)):
        if os.path.exists(candidate):
            os.remove(candidate)


def rotate(backups_dir: str, prefixes: tuple[str, ...], keep: int) -> int:
    snaps = sorted(_snapshots(backups_dir, prefixes), key=os.path.getmtime, reverse=True)
    for stale in snaps[keep:]:
        _remove_snapshot(stale)
    return max(len(snaps) - keep, 0)


def take_snapshot(
    db_path: str,
    backups_dir: str,
    prefix: str,
    keep: int,
    legacy_prefix: str | None = None,
) -> str:
    """Snapshot ``db_path`` via the online backup API, verify it, rotate. Raises on failure."""
    os.makedirs(backups_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime(STAMP_FORMAT)
    dest = os.path.join(backups_dir, f"{prefix}-{stamp}.db")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
            # The copy inherits WAL mode; opening it later would leave -wal/-shm behind.
            dst.execute("PRAGMA journal_mode=DELETE")
            result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
    finally:
        src.close()
    if result != "ok":
        raise RuntimeError(f"integrity check failed on {dest}: {result}")
    prefixes = (prefix,) if legacy_prefix is None else (prefix, legacy_prefix)
    rotate(backups_dir, prefixes, keep)
    return dest
