import os
import sqlite3
import tempfile
import time
import unittest

import db_backup


def _make_wal_db(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE deck (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO deck (name) VALUES ('Pirates')")
    conn.commit()
    return conn


def _touch(path, age_seconds):
    with open(path, "wb") as fh:
        fh.write(b"x")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.backups = os.path.join(self.data_dir, "backups")
        os.makedirs(self.backups)
        self.db_path = os.path.join(self.data_dir, "commander.db")
        self.live = _make_wal_db(self.db_path)

    def tearDown(self):
        self.live.close()
        self.tmp.cleanup()

    def test_snapshot_is_readable_and_leaves_no_sidecars(self):
        dest = db_backup.take_snapshot(self.db_path, self.backups, "cron-commander", keep=5)

        self.assertTrue(os.path.basename(dest).startswith("cron-commander-"))
        check = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
        try:
            self.assertEqual(check.execute("SELECT name FROM deck").fetchone()[0], "Pirates")
            self.assertEqual(check.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        finally:
            check.close()
        leftovers = [f for f in os.listdir(self.backups) if f.endswith(("-wal", "-shm"))]
        self.assertEqual(leftovers, [])

    def test_rotation_never_touches_other_prefixes(self):
        test_snap = os.path.join(self.backups, "startup-commander-test-20260101-000000Z.db")
        stable_startup = os.path.join(self.backups, "startup-commander-20260101-000000Z.db")
        _touch(test_snap, 10_000)
        _touch(stable_startup, 10_000)

        for _ in range(3):
            db_backup.take_snapshot(self.db_path, self.backups, "cron-commander", keep=1)
            time.sleep(1.1)

        self.assertTrue(os.path.exists(test_snap))
        self.assertTrue(os.path.exists(stable_startup))
        cron = [f for f in os.listdir(self.backups) if f.startswith("cron-commander-")]
        self.assertEqual(len(cron), 1)

    def test_stable_prefix_does_not_match_test_channel(self):
        self.assertFalse(db_backup.matches_prefix("startup-commander-test-20260101-000000Z.db", "startup-commander"))
        self.assertTrue(db_backup.matches_prefix("startup-commander-20260101-000000Z.db", "startup-commander"))
        self.assertFalse(db_backup.matches_prefix("commander-test-20260101-000000Z.db", "commander"))

    def test_legacy_cron_files_age_out_but_legacy_test_files_survive(self):
        legacy_stable = os.path.join(self.backups, "commander-20250101-000000Z.db")
        legacy_test = os.path.join(self.backups, "commander-test-20250101-000000Z.db")
        _touch(legacy_stable, 50_000)
        _touch(legacy_test, 50_000)

        db_backup.take_snapshot(
            self.db_path, self.backups, "cron-commander", keep=1, legacy_prefix="commander"
        )

        self.assertFalse(os.path.exists(legacy_stable))
        self.assertTrue(os.path.exists(legacy_test))

    def test_pruning_removes_sidecars_of_pruned_snapshot(self):
        old = os.path.join(self.backups, "cron-commander-20250101-000000Z.db")
        _touch(old, 50_000)
        _touch(old + "-wal", 50_000)
        _touch(old + "-shm", 50_000)

        db_backup.take_snapshot(self.db_path, self.backups, "cron-commander", keep=1)

        for path in (old, old + "-wal", old + "-shm"):
            self.assertFalse(os.path.exists(path), path)

    def test_newest_age_only_considers_own_prefix(self):
        _touch(os.path.join(self.backups, "cron-commander-20260101-000000Z.db"), 5)
        self.assertIsNone(db_backup.newest_snapshot_age(self.backups, "startup-commander"))
        _touch(os.path.join(self.backups, "startup-commander-20260101-000000Z.db"), 30)
        self.assertAlmostEqual(
            db_backup.newest_snapshot_age(self.backups, "startup-commander"), 30, delta=5
        )


class ChannelIsolationTests(unittest.TestCase):
    """Cron (stable) + both containers' startup hooks sharing one backups dir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.backups = os.path.join(self.tmp.name, "backups")
        self.stable = os.path.join(self.tmp.name, "commander.db")
        self.test_db = os.path.join(self.tmp.name, "commander-test.db")
        self.conns = [_make_wal_db(self.stable), _make_wal_db(self.test_db)]

    def tearDown(self):
        for conn in self.conns:
            conn.close()
        self.tmp.cleanup()

    def _run_startup(self, db_path):
        import app as app_module

        original_uri = app_module.app.config["SQLALCHEMY_DATABASE_URI"]
        original_skip = os.environ.get("COMMANDER_SKIP_STARTUP_BACKUP")
        app_module.app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path}"
        os.environ["COMMANDER_SKIP_STARTUP_BACKUP"] = "0"
        try:
            app_module.backup_database_on_startup()
        finally:
            app_module.app.config["SQLALCHEMY_DATABASE_URI"] = original_uri
            os.environ["COMMANDER_SKIP_STARTUP_BACKUP"] = original_skip or "1"

    def _run_cron(self, keep):
        import subprocess
        import sys

        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = {**os.environ, "COMMANDER_DB_FILE": self.stable, "BACKUP_KEEP": str(keep)}
        result = subprocess.run(
            [sys.executable, os.path.join(repo, "scripts", "backup_db.py")],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cron_rotation_keeps_both_startup_sets(self):
        self._run_startup(self.test_db)
        self._run_startup(self.stable)

        for _ in range(2):
            self._run_cron(keep=1)
            time.sleep(1.1)

        names = os.listdir(self.backups)
        self.assertEqual(sum(db_backup.matches_prefix(n, "startup-commander-test") for n in names), 1)
        self.assertEqual(sum(db_backup.matches_prefix(n, "startup-commander") for n in names), 1)
        self.assertEqual(sum(db_backup.matches_prefix(n, "cron-commander") for n in names), 1)
        self.assertEqual([n for n in names if n.endswith(("-wal", "-shm"))], [])


if __name__ == "__main__":
    unittest.main()
