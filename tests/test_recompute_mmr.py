import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest

import app

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import recompute_mmr  # noqa: E402


class RecomputeMmrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "commander.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE deck (id INTEGER PRIMARY KEY, name TEXT, mmr INTEGER, mmr_history_json TEXT);
            CREATE TABLE game (id INTEGER PRIMARY KEY, date TEXT, winner_id INTEGER, mmr_deltas_json TEXT);
            CREATE TABLE game_participant (id INTEGER PRIMARY KEY, game_id INTEGER, player_id INTEGER,
                                           deck_id INTEGER, mmr_delta INTEGER);
            INSERT INTO deck VALUES (1, 'A', 1000, '[]'), (2, 'B', 1000, '[]'), (3, 'Unplayed', 1000, '[]');
            """
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def _add_game(self, game_id, date, winner_player, rated=True):
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO game (id, date, winner_id) VALUES (?, ?, ?)", (game_id, date, winner_player))
        marker = 0 if rated else None
        conn.execute("INSERT INTO game_participant (game_id, player_id, deck_id, mmr_delta) VALUES (?, 1, 1, ?)",
                     (game_id, marker))
        conn.execute("INSERT INTO game_participant (game_id, player_id, deck_id, mmr_delta) VALUES (?, 2, 2, ?)",
                     (game_id, marker))
        conn.commit()
        conn.close()

    def _run(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = recompute_mmr.main([self.db_path, *args])
        return code, out.getvalue()

    def _deck(self, deck_id):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute("SELECT mmr, mmr_history_json FROM deck WHERE id = ?", (deck_id,)).fetchone()
        finally:
            conn.close()

    def test_constants_and_formula_match_app(self):
        self.assertEqual(recompute_mmr.STARTING_MMR, app.STARTING_MMR)
        self.assertEqual(recompute_mmr.K_FACTOR, app.K_FACTOR)
        self.assertEqual(recompute_mmr.MMR_FLOOR, app.MMR_FLOOR)
        for mmrs, winner in [([1000, 1000], 0), ([1200, 950, 1010, 1100], 2)]:
            self.assertEqual(recompute_mmr.calculate_mmr_deltas(mmrs, winner),
                             app.calculate_mmr_deltas(mmrs, winner))

    def test_dry_run_reports_without_writing(self):
        self._add_game(1, "2026-01-01 20:00:00", 1)

        code, out = self._run()

        self.assertEqual(code, 0)
        self.assertIn("2 deck(s) differ", out)
        self.assertIn("dry run", out)
        self.assertEqual(self._deck(1)[0], 1000)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "backups")))

    def test_apply_replays_by_date_and_backs_up_first(self):
        self._add_game(1, "2026-02-01 20:00:00", 2)
        self._add_game(2, "2026-01-01 20:00:00", 1)
        self._add_game(3, "2025-01-01 20:00:00", 2, rated=False)

        code, _ = self._run("--apply")

        self.assertEqual(code, 0)
        mmr, history_json = self._deck(1)
        history = json.loads(history_json)
        self.assertEqual([e["game_id"] for e in history], [2, 1])
        self.assertEqual(history[-1]["mmr_after"], mmr)
        self.assertEqual(self._deck(3)[0], 1000)
        backups = os.listdir(os.path.join(self.tmp.name, "backups"))
        self.assertEqual(len([b for b in backups if b.startswith("pre-mmr-recompute-commander-")]), 1)

    def test_already_consistent_database_reports_no_differences(self):
        self._add_game(1, "2026-01-01 20:00:00", 1)
        self._run("--apply")

        code, out = self._run()

        self.assertEqual(code, 0)
        self.assertIn("0 deck(s) differ", out)


if __name__ == "__main__":
    unittest.main()
