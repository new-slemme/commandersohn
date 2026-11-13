#!/usr/bin/env python3
"""Replay deck MMR chronologically from recorded games.

Only games that were rated when recorded (any participant has a non-NULL
mmr_delta) are replayed; pre-MMR games stay unrated. Every deck starts at
STARTING_MMR and games are applied in (date, id) order, which repairs drift from
deleted or backdated games.

Dry run by default: prints per-deck differences and changes nothing.

    python3 scripts/recompute_mmr.py data/commander-test.db
    python3 scripts/recompute_mmr.py data/commander-test.db --apply

--apply takes a WAL-safe snapshot (backups/pre-mmr-recompute-<db>-<stamp>.db)
first and aborts if that fails. Does not import app.py, so no migrations run.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

import db_backup  # noqa: E402

# Must match app.py (asserted by tests/test_recompute_mmr.py).
STARTING_MMR = 1000
K_FACTOR = 48
MMR_FLOOR = 100
BACKUP_KEEP = 20


def calculate_mmr_deltas(deck_mmrs: list[int], winner_index: int) -> list[int]:
    total = sum(deck_mmrs)
    return [
        round(K_FACTOR * ((1 if i == winner_index else 0) - mmr / total))
        for i, mmr in enumerate(deck_mmrs)
    ]


def load_rated_games(conn: sqlite3.Connection) -> list[dict]:
    games = conn.execute(
        """
        SELECT g.id, g.date, g.winner_id FROM game g
        WHERE EXISTS (SELECT 1 FROM game_participant gp
                      WHERE gp.game_id = g.id AND gp.mmr_delta IS NOT NULL)
        ORDER BY g.date, g.id
        """
    ).fetchall()
    rated = []
    for game_id, date, winner_id in games:
        rows = conn.execute(
            "SELECT id, player_id, deck_id FROM game_participant WHERE game_id = ? ORDER BY id",
            (game_id,),
        ).fetchall()
        rated.append({"id": game_id, "date": date, "winner_id": winner_id, "rows": rows})
    return rated


def replay(games: list[dict]) -> dict:
    mmr: dict[int, int] = {}
    history: dict[int, list] = {}
    participant_deltas: dict[int, int] = {}
    game_deltas: dict[int, list] = {}
    for game in games:
        rows = game["rows"]
        deck_ids = [deck_id for _, _, deck_id in rows]
        winner_deck = next((d for _, p, d in rows if p == game["winner_id"]), None)
        if winner_deck is None or len(deck_ids) < 2 or len(set(deck_ids)) != len(deck_ids):
            continue
        deltas = calculate_mmr_deltas([mmr.get(d, STARTING_MMR) for d in deck_ids], deck_ids.index(winner_deck))
        for (row_id, _, deck_id), delta in zip(rows, deltas):
            new_mmr = max(MMR_FLOOR, mmr.get(deck_id, STARTING_MMR) + delta)
            mmr[deck_id] = new_mmr
            history.setdefault(deck_id, []).append(
                {"game_id": game["id"], "delta": delta, "mmr_after": new_mmr, "date": game["date"]}
            )
            participant_deltas[row_id] = delta
        game_deltas[game["id"]] = [{"deck_id": d, "delta": x} for d, x in zip(deck_ids, deltas)]
    return {"mmr": mmr, "history": history, "participant_deltas": participant_deltas, "game_deltas": game_deltas}


def diff(conn: sqlite3.Connection, result: dict) -> list[tuple[int, str, int, int]]:
    changes = []
    for deck_id, name, current in conn.execute("SELECT id, name, mmr FROM deck ORDER BY id"):
        target = result["mmr"].get(deck_id, STARTING_MMR)
        if current != target:
            changes.append((deck_id, name, current, target))
    return changes


def apply(conn: sqlite3.Connection, result: dict) -> None:
    with conn:
        for (deck_id,) in conn.execute("SELECT id FROM deck").fetchall():
            conn.execute(
                "UPDATE deck SET mmr = ?, mmr_history_json = ? WHERE id = ?",
                (result["mmr"].get(deck_id, STARTING_MMR), json.dumps(result["history"].get(deck_id, [])), deck_id),
            )
        for row_id, delta in result["participant_deltas"].items():
            conn.execute("UPDATE game_participant SET mmr_delta = ? WHERE id = ?", (delta, row_id))
        for game_id, deltas in result["game_deltas"].items():
            conn.execute("UPDATE game SET mmr_deltas_json = ? WHERE id = ?", (json.dumps(deltas), game_id))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("db_path")
    parser.add_argument("--apply", action="store_true", help="write changes (after a hot backup)")
    args = parser.parse_args(argv)
    if not os.path.exists(args.db_path):
        print(f"[mmr] database not found: {args.db_path}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(args.db_path)
    try:
        result = replay(load_rated_games(conn))
        changes = diff(conn, result)
        for deck_id, name, current, target in changes:
            print(f"[mmr] deck {deck_id} {name!r}: {current} -> {target} ({target - current:+d})")
        print(f"[mmr] {len(changes)} deck(s) differ; {len(result['game_deltas'])} rated game(s) replayed")
        if not args.apply:
            print("[mmr] dry run — nothing written (use --apply)")
            return 0
        backups_dir = os.path.join(os.path.dirname(os.path.abspath(args.db_path)), "backups")
        stem = os.path.splitext(os.path.basename(args.db_path))[0]
        snapshot = db_backup.take_snapshot(args.db_path, backups_dir, f"pre-mmr-recompute-{stem}", BACKUP_KEEP)
        print(f"[mmr] backup written: {snapshot}")
        apply(conn, result)
        print("[mmr] applied")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
