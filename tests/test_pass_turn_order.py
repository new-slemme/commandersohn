import json
import unittest
from datetime import datetime

import app as m
from tests import test_browsing as fixtures


class PassTurnOrderTests(unittest.TestCase):
    setUp = fixtures.BrowsingTests.setUp
    deck = fixtures.BrowsingTests.deck
    game = fixtures.BrowsingTests.game
    login = fixtures.BrowsingTests.login

    def _table(self, starting_player_id, active_player_id, turn=1, life=None, extra=None):
        # Four seats in DOM order; clockwise order is seats 1 -> 2 -> 4 -> 3.
        self.ids = [self.a.id, self.b.id, self.c.id, self.secret.id]
        state = {
            "life": life or {str(pid): 40 for pid in self.ids},
            "flags": {}, "card_state": {}, "version": 0,
            "turn": turn, "active_player_id": active_player_id,
        }
        if starting_player_id is not None:
            state["starting_player_id"] = starting_player_id
        state.update(extra or {})
        m.db.session.add(m.ActiveGame(
            token="turns", host_user_id=self.user.id, pod_id=self.pod.id,
            participants_json=json.dumps([
                {"player_id": pid, "player_name": str(pid), "seat_position": i + 1}
                for i, pid in enumerate(self.ids)
            ]),
            state_json=json.dumps(state),
            created_at=datetime.utcnow(), updated_at=datetime.utcnow(),
        ))
        m.db.session.commit()
        self.login(self.user)

    def _pass(self, player_id):
        response = self.client.post("/api/game/turns/state", json={"player_id": player_id, "pass_turn": True})
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()
        return data["active_player_id"], data["turn"]

    def test_pass_turn_moves_clockwise_and_counts_rounds_from_starting_player(self):
        s1, s2, s3, s4 = [self.a.id, self.b.id, self.c.id, self.secret.id]
        self._table(starting_player_id=s4, active_player_id=s4)
        self.assertEqual(self._pass(s4), (s3, 1))
        self.assertEqual(self._pass(s3), (s1, 1))
        self.assertEqual(self._pass(s1), (s2, 1))
        self.assertEqual(self._pass(s2), (s4, 2))

    def test_host_turn_override_does_not_leave_stale_round_progress(self):
        s1, s2, s3, s4 = [self.a.id, self.b.id, self.c.id, self.secret.id]
        self._table(starting_player_id=s1, active_player_id=s1,
                    extra={"passed": [s1, s2, s4]})
        self.assertEqual(self._pass(s1), (s2, 1))

    def test_eliminated_players_are_skipped_and_their_seat_still_ends_the_round(self):
        s1, s2, s3, s4 = [self.a.id, self.b.id, self.c.id, self.secret.id]
        life = {str(s1): 0, str(s2): 40, str(s3): 40, str(s4): 40}
        self._table(starting_player_id=s1, active_player_id=s3, turn=2, life=life)
        self.assertEqual(self._pass(s3), (s2, 3))

    def test_missing_starting_player_falls_back_to_first_seat(self):
        s1, s2, s3, s4 = [self.a.id, self.b.id, self.c.id, self.secret.id]
        self._table(starting_player_id=None, active_player_id=s3)
        self.assertEqual(self._pass(s3), (s1, 2))

    def test_start_game_records_starting_player(self):
        self.login(self.user)
        response = self.client.post("/api/start_game", json={
            "participants": [
                {"player_id": self.a.id, "deck_id": self.red.id},
                {"player_id": self.b.id, "deck_id": self.blue.id},
                {"player_id": self.c.id, "deck_id": self.empty.id},
            ],
            "starting_player": self.b.id,
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        token = response.get_json()["token"]
        state = json.loads(m.ActiveGame.query.filter_by(token=token).one().state_json)
        self.assertEqual(state["starting_player_id"], self.b.id)
        self.assertEqual(state["active_player_id"], self.b.id)


if __name__ == "__main__":
    unittest.main()
