import os
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta

import app


class ApiHomepageScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        app.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{os.path.join(cls._tmpdir.name, 'homepage.sqlite')}",
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmpdir.cleanup()

    def setUp(self):
        with app.app.app_context():
            app.db.session.remove()
            app.db.drop_all()
            app.db.create_all()

    def _game(self, pod, players, decks, when):
        game = app.Game(winner_id=players[0].id, pod_id=pod.id, date=when)
        app.db.session.add(game)
        app.db.session.flush()
        for seat, (player, deck) in enumerate(zip(players, decks), start=1):
            app.db.session.add(app.GameParticipant(
                game_id=game.id, player_id=player.id, deck_id=deck.id, seat_position=seat,
            ))
        return game

    def _seed(self):
        user = app.User(username="member", display_name="Member", password_hash="x", is_active=True)
        app.db.session.add(user)
        app.db.session.flush()
        mine = app.Pod(name="Mine", slug="mine", is_active=True)
        theirs = app.Pod(name="Theirs", slug="theirs", is_active=True)
        me = app.Player(name="Me", user_id=user.id)
        buddy = app.Player(name="Buddy")
        stranger = app.Player(name="Stranger")
        rival = app.Player(name="Rival")
        app.db.session.add_all([mine, theirs, me, buddy, stranger, rival])
        app.db.session.flush()
        decks = {p.name: app.Deck(name=f"{p.name} Deck", commander=f"{p.name} Cmd", player_id=p.id)
                 for p in (me, buddy, stranger, rival)}
        app.db.session.add_all(decks.values())
        app.db.session.add_all([
            app.PodMembership(pod_id=mine.id, player_id=me.id),
            app.PodMembership(pod_id=mine.id, player_id=buddy.id),
            app.PodMembership(pod_id=theirs.id, player_id=stranger.id),
            app.PodMembership(pod_id=theirs.id, player_id=rival.id),
        ])
        app.db.session.flush()
        now = datetime.utcnow()
        self._game(mine, [me, buddy], [decks["Me"], decks["Buddy"]], now - timedelta(days=2))
        self._game(theirs, [stranger, rival], [decks["Stranger"], decks["Rival"]], now)
        self._game(theirs, [rival, stranger], [decks["Rival"], decks["Stranger"]], now - timedelta(days=1))
        app.db.session.commit()
        return user.id

    def test_homepage_only_reports_games_from_callers_pod(self):
        with app.app.app_context():
            user_id = self._seed()
            client = app.app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = user_id

            body = client.get("/api/homepage").get_json()

            self.assertEqual(body["total_games"], 1)
            self.assertEqual(body["last_game"]["winner"], "Me")
            self.assertNotIn("Stranger", {p["name"] for p in body["players"]})


class OutboundLookupAuthTests(unittest.TestCase):
    """Endpoints that hit Scryfall/Spellbook/gallery must not be callable anonymously."""

    def test_anonymous_requests_are_rejected_before_any_outbound_call(self):
        client = app.app.test_client()
        requests_ = [
            ("get", "/api/card-art?name=Sol%20Ring"),
            ("get", "/api/gallery-image?id=abc"),
            ("get", "/api/cards/autocomplete?q=sol"),
            ("get", "/api/cards/named?exact=Sol%20Ring"),
            ("post", "/api/commander-bracket"),
        ]
        with unittest.mock.patch.object(app.requests, "get") as http_get, \
                unittest.mock.patch.object(app.requests, "post") as http_post:
            for method, url in requests_:
                response = getattr(client, method)(url, json={"cards": ["Sol Ring"]} if method == "post" else None)
                self.assertEqual(response.status_code, 401, url)
            http_get.assert_not_called()
            http_post.assert_not_called()


class PublicAssetRouteTests(unittest.TestCase):
    def test_service_worker_and_favicon_load_without_login(self):
        client = app.app.test_client()

        worker = client.get("/sw.js")
        icon = client.get("/favicon.ico")

        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker.headers.get("Service-Worker-Allowed"), "/")
        self.assertEqual(icon.status_code, 200)
        self.assertTrue(icon.mimetype.startswith("image/"))


if __name__ == "__main__":
    unittest.main()
