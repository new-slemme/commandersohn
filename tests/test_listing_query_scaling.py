"""List query regressions using real SQL on a separate in-memory Flask app.

Run in the parent's configured test environment with unittest discovery.
Fixtures never drop, rebind or write the application's configured database.
"""
import json
import re
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

from flask import Flask, session
from sqlalchemy import event

import app as m


class ListingQueryScalingTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='listing-test-only',
                               SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
        m.db.init_app(self.app)
        self.app.add_url_rule('/api/games', view_func=m.api_games_list)
        with self.app.app_context():
            m.db.create_all()
            self.engine = m.db.engine
            admin = m.User(username='listing-admin', display_name='Admin',
                           password_hash='unused', is_admin=True, is_active=True)
            member = m.User(username='listing-member', display_name='Member',
                            password_hash='unused', is_active=True)
            m.db.session.add_all([admin, member])
            m.db.session.flush()
            player = m.Player(name='Member', user_id=member.id)
            outsider = m.Player(name='Outsider')
            pod = m.Pod(name='Visible', slug='listing-visible', owner_user_id=admin.id)
            private = m.Pod(name='Private', slug='listing-private', owner_user_id=admin.id)
            m.db.session.add_all([player, outsider, pod, private])
            m.db.session.flush()
            m.db.session.add_all([
                m.PodMembership(pod_id=pod.id, player_id=player.id),
                m.PodMembership(pod_id=private.id, player_id=outsider.id),
            ])
            self.uid, self.member_uid = admin.id, member.id
            self.pid, self.outsider = player.id, outsider.id
            self.pod_id, self.private_id = pod.id, private.id
            m.db.session.commit()
        self.addCleanup(self.engine.dispose)
        self.client = self.app.test_client()
        self.login(self.uid)
        self.games = []

    def login(self, uid):
        with self.client.session_transaction() as state:
            state.clear()
            state.update(user_id=uid, active_pod_id=self.pod_id)

    @contextmanager
    def statements(self):
        queries = []

        def capture(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        event.listen(self.engine, 'before_cursor_execute', capture)
        try:
            yield queries
        finally:
            event.remove(self.engine, 'before_cursor_execute', capture)

    def read_api(self, query=''):
        with self.statements() as queries:
            response = self.client.get('/api/games' + query)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json(), queries

    def read_decks(self, query, uid=None):
        # Exercise the actual listing builder, without template summary calls
        # obscuring which work happens before pagination.
        with self.app.test_request_context('/decks?' + query):
            session.update(user_id=uid or self.uid, active_pod_id=self.pod_id)
            with self.statements() as queries:
                result = m.build_decks_listing()
                snapshot = {
                    'ids': [d.id for d in result['decks']],
                    'total': result['pagination'].total,
                    'stale': result['deck_tags_stale'],
                    'stale_count': result['stale_deck_count'],
                    'banner': result['show_tags_refresh_banner'],
                }
        return snapshot, queries

    def add_games(self, start, stop):
        with self.app.app_context():
            for index in range(start, stop):
                player = m.Player(name=f'Winner {index}')
                m.db.session.add(player)
                m.db.session.flush()
                art_field = ('commander_local_art_custom', 'custom_commander_art_url',
                             'commander_local_art_crop', 'commander_art_crop_url')[index % 4]
                art = f'https://example.test/art-{index}.jpg'
                deck = m.Deck(name=f'Deck {index}', commander=f'Fallback {index}',
                              commander_name=f'Commander {index}' if index % 2 else None,
                              player_id=player.id, decklist_text='100 Island',
                              **{art_field: art})
                peer_deck = m.Deck(name=f'Peer deck {index}', commander='Peer',
                                   player_id=self.pid, decklist_text='100 Mountain')
                m.db.session.add_all([deck, peer_deck])
                m.db.session.flush()
                game = m.Game(pod_id=self.pod_id, winner_id=player.id,
                              date=datetime(2026, 1, 1) + timedelta(days=index),
                              win_type='combat', ending_turn=8)
                m.db.session.add(game)
                m.db.session.flush()
                m.db.session.add_all([
                    m.GameParticipant(game_id=game.id, player_id=player.id,
                                      deck_id=deck.id, seat_position=1),
                    m.GameParticipant(game_id=game.id, player_id=self.pid,
                                      deck_id=peer_deck.id, seat_position=2),
                ])
                self.games.append(dict(id=game.id, winner=player.id, deck=deck.id,
                                       art=art, commander=deck.commander_name or deck.commander))
            m.db.session.commit()

    def test_api_query_count_stays_constant_and_omits_unused_deck_columns(self):
        self.add_games(0, 3)
        small, before = self.read_api('?per_page=100')
        self.assertEqual(small['total'], 3)
        self.add_games(3, 30)
        large, after = self.read_api('?per_page=100')
        self.assertEqual(large['total'], 30)
        self.assertEqual(len(after), len(before), after)
        self.assertLess(len(after), 15)
        sql = '\n'.join(after).lower()
        for column in ('decklist_text', 'card_print_prefs_json', 'tags_json', 'mmr_history_json'):
            self.assertNotIn(column, sql)
        self.assertEqual([g['id'] for g in large['games']], [g['id'] for g in reversed(self.games)])
        for game, expected in zip(large['games'], reversed(self.games)):
            self.assertEqual(game['winner']['id'], expected['winner'])
            seat = next(p for p in game['participants'] if p['won'])
            self.assertEqual(seat['deck_id'], expected['deck'])
            self.assertEqual(seat['commander'], expected['commander'])
            self.assertEqual(seat['art_url'], expected['art'])
            self.assertEqual(seat['art_poster_url'], expected['art'])
            self.assertEqual(len(game['participants']), 2)

    def test_api_pagination_combined_filters_and_pod_scope(self):
        self.add_games(0, 6)
        with self.app.app_context():
            # A newer private game must not disturb the visible pod's pages.
            private = m.Game(pod_id=self.private_id, winner_id=self.outsider,
                             date=datetime(2026, 2, 1))
            m.db.session.add(private)
            m.db.session.commit()
        page, _ = self.read_api('?per_page=2&page=2')
        self.assertEqual((page['page'], page['pages'], page['total'], page['per_page']), (2, 3, 6, 2))
        self.assertEqual([g['id'] for g in page['games']], [g['id'] for g in self.games[::-1][2:4]])
        target = self.games[3]
        filtered, _ = self.read_api(
            f'?player_id={self.pid}&deck_id={target["deck"]}&winner_id={target["winner"]}'
            '&date_from=2026-01-04&date_to=2026-01-04')
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(filtered['games'][0]['id'], target['id'])
        self.assertEqual(len(filtered['games'][0]['participants']), 2)
        self.login(self.member_uid)
        scoped, _ = self.read_api('?scope=all')
        self.assertEqual(scoped['total'], 6)
        self.assertEqual({g['id'] for g in scoped['games']}, {g['id'] for g in self.games})

    def seed_mechanics(self):
        ids = []
        with self.app.app_context():
            for index in range(12):
                deck = m.Deck(name=f'Mechanic {index:02}', commander='Commander',
                              player_id=self.pid, decklist_text='100 Island')
                diagnostics = {'strategies': {'tokens': {'cards': ['Island']}}} if index % 2 == 0 else {}
                m.apply_deck_tags(deck, {'poison': True} if index % 2 else {'proliferate': True}, diagnostics)
                if index >= 10:
                    deck.tags_version = m.DECK_TAGS_VERSION - 1
                m.db.session.add(deck)
                m.db.session.flush()
                ids.append(deck.id)
            energy = m.Deck(name='Energy', commander='Commander', player_id=self.pid,
                            decklist_text='100 Mountain')
            m.apply_deck_tags(energy, {'energy': True},
                              {'strategies': {'tokens': {'cards': ['Mountain']}}})
            corrupt = m.Deck(name='Corrupt tags', commander='Commander', player_id=self.pid,
                             tags_json='{broken', decklist_text='100 Swamp')
            m.db.session.add_all([energy, corrupt])
            m.db.session.flush()
            energy_id = energy.id
            m.db.session.commit()
        return ids, energy_id

    def metadata_projection(self, queries):
        projections = [re.split(r'\bfrom\b', sql.lower(), maxsplit=1)[0] for sql in queries]
        matches = [p for p in projections if 'deck.tags_json' in p and 'deck.name' not in p]
        self.assertEqual(len(matches), 1, queries)
        return matches[0]

    def test_mechanic_only_reads_tags_before_pagination_and_checks_staleness_per_page(self):
        ids, _ = self.seed_mechanics()
        for page, expected, stale_count in ((1, ids[:10], 0), (2, ids[10:], 2)):
            with self.subTest(page=page), \
                    patch.object(m, 'get_deck_tag_summary', wraps=m.get_deck_tag_summary) as summary, \
                    patch.object(m, 'is_deck_tags_stale', wraps=m.is_deck_tags_stale) as stale, \
                    patch.object(m, 'compute_deck_tags', side_effect=AssertionError('browse must not refresh')):
                result, queries = self.read_decks(f'mechanic=poison&per_page=10&page={page}')
                self.assertEqual(result['ids'], expected)
                self.assertEqual(result['total'], 12)
                self.assertEqual(result['stale_count'], stale_count)
                self.assertEqual(result['banner'], bool(stale_count))
                summary.assert_not_called()
                self.assertEqual([call.args[0].id for call in stale.call_args_list], expected)
                projection = self.metadata_projection(queries)
                self.assertNotIn('decklist_text', projection)
                self.assertNotIn('tags_version', projection)

    def test_mechanic_any_and_combined_strategy_freshness_keep_their_results(self):
        ids, energy = self.seed_mechanics()
        cases = [
            ('mechanic=poison&mechanic=energy', [energy] + ids),
            ('mechanic=poison&strategy=tokens', ids[::2]),
            ('mechanic=poison&freshness=current', ids[:10]),
            ('mechanic=poison&strategy=tokens&freshness=stale', [ids[10]]),
            ('mechanic=poison&mechanic=energy&strategy=tokens&freshness=current', [energy] + ids[:10:2]),
        ]
        for query, expected in cases:
            with self.subTest(query=query):
                result, queries = self.read_decks(query, self.member_uid)
                self.assertEqual(result['ids'], expected)
                if 'strategy=' in query or 'freshness=' in query:
                    self.assertIn('decklist_text', self.metadata_projection(queries))

    def test_mechanic_filter_preserves_owner_visibility(self):
        ids, _ = self.seed_mechanics()
        with self.app.app_context():
            m.db.session.add(m.Deck(name='Foreign poison deck', commander='Commander',
                                   player_id=self.outsider, tags_json=json.dumps({'poison': True})))
            m.db.session.commit()
        result, _ = self.read_decks('mechanic=poison', self.member_uid)
        self.assertEqual(result['ids'], ids)
        self.assertEqual(result['total'], 12)


if __name__ == '__main__':
    unittest.main()
