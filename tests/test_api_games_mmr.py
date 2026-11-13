import json
import os
import tempfile
import unittest

import app


class ApiGamesMmrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_path = os.path.join(cls._tmpdir.name, "api_games_mmr.sqlite")
        app.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{cls._db_path}",
            WTF_CSRF_ENABLED=False,
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        with app.app.app_context():
            app.db.session.remove()
            app.db.drop_all()
            app.db.create_all()

    def _seed(self):
        admin = app.User(
            username="admin-user",
            display_name="Admin User",
            password_hash="hashed",
            is_active=True,
            is_admin=True,
        )
        app.db.session.add(admin)

        pod = app.Pod(name=app.DEFAULT_POD_NAME, slug=app.DEFAULT_POD_SLUG, is_active=True)
        app.db.session.add(pod)

        p1 = app.Player(name="Player 1")
        p2 = app.Player(name="Player 2")
        app.db.session.add_all([p1, p2])
        app.db.session.flush()

        d1 = app.Deck(name="Deck 1", commander="Cmd 1", player_id=p1.id)
        d2 = app.Deck(name="Deck 2", commander="Cmd 2", player_id=p2.id)
        app.db.session.add_all([d1, d2])
        app.db.session.flush()
        app.db.session.add_all([
            app.PodMembership(pod_id=pod.id, player_id=p1.id),
            app.PodMembership(pod_id=pod.id, player_id=p2.id),
        ])
        app.db.session.commit()

        return admin.id, p1.id, p2.id, d1.id, d2.id

    def test_post_api_games_updates_mmr(self):
        with app.app.app_context():
            admin_id, p1_id, p2_id, d1_id, d2_id = self._seed()
            client = app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = admin_id

            response = client.post(
                "/api/games",
                json={
                    "winner_id": p1_id,
                    "participants": [
                        {"player_id": p1_id, "deck_id": d1_id, "seat_position": 1},
                        {"player_id": p2_id, "deck_id": d2_id, "seat_position": 2},
                    ],
                },
            )

            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))

            # Deck MMR updated: winner gained, loser lost.
            d1 = app.db.session.get(app.Deck, d1_id)
            d2 = app.db.session.get(app.Deck, d2_id)
            self.assertGreater(d1.mmr, app.STARTING_MMR)
            self.assertLess(d2.mmr, app.STARTING_MMR)

            # Per-deck history appended.
            h1 = json.loads(d1.mmr_history_json)
            h2 = json.loads(d2.mmr_history_json)
            self.assertEqual(len(h1), 1)
            self.assertEqual(len(h2), 1)
            self.assertGreater(h1[0]["delta"], 0)
            self.assertLess(h2[0]["delta"], 0)
            self.assertEqual(h1[0]["mmr_after"], d1.mmr)

            # Game.mmr_deltas_json written for both decks.
            game = app.Game.query.order_by(app.Game.id.desc()).first()
            self.assertIsNotNone(game.mmr_deltas_json)
            deltas = {row["deck_id"]: row["delta"] for row in json.loads(game.mmr_deltas_json)}
            self.assertEqual(set(deltas), {d1_id, d2_id})
            self.assertGreater(deltas[d1_id], 0)
            self.assertLess(deltas[d2_id], 0)

            # Participant rows carry their mmr_delta.
            parts = app.GameParticipant.query.filter_by(game_id=game.id).all()
            self.assertTrue(all(part.mmr_delta is not None for part in parts))

    def _login_and_add_borrow_targets(self):
        admin_id, p1_id, p2_id, d1_id, d2_id = self._seed()
        pod = app.Pod.query.filter_by(slug=app.DEFAULT_POD_SLUG).one()
        other_pod = app.Pod(name="Other Pod", slug="other-pod", is_active=True)
        p3 = app.Player(name="Podmate")
        outsider = app.Player(name="Outsider")
        app.db.session.add_all([other_pod, p3, outsider])
        app.db.session.flush()
        d3 = app.Deck(name="Podmate Deck", commander="Cmd 3", player_id=p3.id)
        foreign = app.Deck(name="Foreign Deck", commander="Cmd 4", player_id=outsider.id)
        app.db.session.add_all([
            d3, foreign,
            app.PodMembership(pod_id=pod.id, player_id=p3.id),
            app.PodMembership(pod_id=other_pod.id, player_id=outsider.id),
        ])
        app.db.session.commit()
        client = app.app.test_client()
        with client.session_transaction() as session:
            session["user_id"] = admin_id
        return client, p1_id, p2_id, d1_id, d3.id, foreign.id

    def _post_borrow(self, client, p1_id, d1_id, p2_id, borrowed_deck_id):
        return client.post("/api/games", json={
            "winner_id": p1_id,
            "participants": [
                {"player_id": p1_id, "deck_id": d1_id, "seat_position": 1},
                {"player_id": p2_id, "deck_id": borrowed_deck_id, "seat_position": 2, "borrow": True},
            ],
        })

    def test_borrowing_deck_from_another_pod_is_rejected_and_mmr_untouched(self):
        with app.app.app_context():
            client, p1_id, p2_id, d1_id, _, foreign_id = self._login_and_add_borrow_targets()

            response = self._post_borrow(client, p1_id, d1_id, p2_id, foreign_id)

            self.assertIn(response.status_code, (400, 403), response.get_data(as_text=True))
            self.assertEqual(app.Game.query.count(), 0)
            foreign = app.db.session.get(app.Deck, foreign_id)
            self.assertIn(foreign.mmr, (None, app.STARTING_MMR))

    def test_borrowing_podmate_deck_records_lender(self):
        with app.app.app_context():
            client, p1_id, p2_id, d1_id, d3_id, _ = self._login_and_add_borrow_targets()
            lender_id = app.db.session.get(app.Deck, d3_id).player_id

            response = self._post_borrow(client, p1_id, d1_id, p2_id, d3_id)

            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            row = app.GameParticipant.query.filter_by(player_id=p2_id).one()
            self.assertEqual(row.borrowed_from_player_id, lender_id)

    def test_same_deck_twice_in_one_game_is_rejected(self):
        with app.app.app_context():
            client, p1_id, p2_id, d1_id, _, _ = self._login_and_add_borrow_targets()

            response = self._post_borrow(client, p1_id, d1_id, p2_id, d1_id)

            self.assertEqual(response.status_code, 400, response.get_data(as_text=True))
            self.assertEqual(app.Game.query.count(), 0)

    def _record(self, client, winner, p1_id, d1_id, p2_id, d2_id, date=None):
        payload = {
            "winner_id": winner,
            "participants": [
                {"player_id": p1_id, "deck_id": d1_id, "seat_position": 1},
                {"player_id": p2_id, "deck_id": d2_id, "seat_position": 2},
            ],
        }
        if date:
            payload["date"] = date
        response = client.post("/api/games", json=payload)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()["id"]

    def _admin_client(self):
        admin_id, p1_id, p2_id, d1_id, d2_id = self._seed()
        client = app.app.test_client()
        with client.session_transaction() as session:
            session["user_id"] = admin_id
            session["_csrf_token"] = "t"
        return client, p1_id, p2_id, d1_id, d2_id

    def test_deleting_only_game_restores_starting_mmr(self):
        with app.app.app_context():
            client, p1_id, p2_id, d1_id, d2_id = self._admin_client()
            game_id = self._record(client, p1_id, p1_id, d1_id, p2_id, d2_id)

            response = client.post(f"/games/{game_id}/delete", data={"_csrf_token": "t"})

            self.assertEqual(response.status_code, 302)
            app.db.session.expire_all()
            for deck_id in (d1_id, d2_id):
                deck = app.db.session.get(app.Deck, deck_id)
                self.assertEqual(deck.mmr, app.STARTING_MMR)
                self.assertEqual(json.loads(deck.mmr_history_json), [])

    def test_api_delete_drops_history_entry_and_keeps_later_points_consistent(self):
        with app.app.app_context():
            client, p1_id, p2_id, d1_id, d2_id = self._admin_client()
            first = self._record(client, p1_id, p1_id, d1_id, p2_id, d2_id)
            second = self._record(client, p2_id, p1_id, d1_id, p2_id, d2_id)

            response = client.delete(f"/api/games/{first}")

            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            app.db.session.expire_all()
            for deck_id in (d1_id, d2_id):
                deck = app.db.session.get(app.Deck, deck_id)
                history = json.loads(deck.mmr_history_json)
                self.assertEqual([entry["game_id"] for entry in history], [second])
                self.assertEqual(history[-1]["mmr_after"], deck.mmr)
                self.assertEqual(deck.mmr, app.STARTING_MMR + history[-1]["delta"])

    def test_history_entry_uses_game_date_not_insert_time(self):
        with app.app.app_context():
            client, p1_id, p2_id, d1_id, d2_id = self._admin_client()
            self._record(client, p1_id, p1_id, d1_id, p2_id, d2_id, date="2025-03-01")

            history = json.loads(app.db.session.get(app.Deck, d1_id).mmr_history_json)

            self.assertTrue(history[0]["date"].startswith("2025-03-01"), history[0]["date"])


if __name__ == "__main__":
    unittest.main()
