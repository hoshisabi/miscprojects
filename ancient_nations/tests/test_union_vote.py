"""
Union votes (Vellum's ruling, 2026-12-20).

Alliance age is capped so that it can reach UNION_VOTE_MIN_AGE; before, the cap
was ALLIANCE_TIER_AGES[-1] + 1 (76) and the vote age is 90, so no vote could
fire. No vote is called while only two nations are alive. UNION_VOTE_CHANCE
is 0.01.

Run from ancient_nations/:
    uv run python -m unittest tests.test_union_vote -v
"""

import unittest
from unittest import mock

import ai
import constants
from engine import GameSession
from nation import DiplomaticStatus


def _ally(a, b, age=0):
    a.diplomacy[b.idx] = b.diplomacy[a.idx] = DiplomaticStatus.ALLIANCE
    a.alliance_age[b.idx] = b.alliance_age[a.idx] = age


class TestAllianceAgeReachesVote(unittest.TestCase):

    def test_age_reaches_union_vote_min_age(self):
        game = GameSession(seed=1).game
        a, b = game.nations[0], game.nations[1]
        _ally(a, b)
        for _ in range(constants.UNION_VOTE_MIN_AGE + 20):
            a.tick_diplomacy()
            b.tick_diplomacy()
        self.assertGreaterEqual(min(a.alliance_age[b.idx], b.alliance_age[a.idx]),
                                constants.UNION_VOTE_MIN_AGE)

    def test_age_still_capped(self):
        game = GameSession(seed=1).game
        a, b = game.nations[0], game.nations[1]
        _ally(a, b)
        for _ in range(500):
            a.tick_diplomacy()
        cap = max(constants.ALLIANCE_TIER_AGES[-1], constants.UNION_VOTE_MIN_AGE) + 1
        self.assertEqual(a.alliance_age[b.idx], cap)


class TestUnionVoteGuards(unittest.TestCase):

    def setUp(self):
        self.game = GameSession(seed=1).game
        nations = self.game.nations
        self.larger, self.smaller = sorted(nations[:2], key=lambda n: -len(n.tiles))
        self.assertGreaterEqual(len(self.larger.tiles), len(self.smaller.tiles))
        self.assertGreater(len(nations), 2, 'fixture needs a third nation to remove')
        _ally(self.larger, self.smaller, constants.UNION_VOTE_MIN_AGE)
        self.calls = []
        self.game.peaceful_annex = lambda *args: self.calls.append(args)

    def _vote(self, roll):
        with mock.patch.object(ai.random, 'random', return_value=roll):
            self.game.ai[self.larger.idx]._check_union_vote(
                self.smaller, self.game.turn, constants.UNION_VOTE_MIN_AGE)

    def test_vote_fires_with_three_alive(self):
        self._vote(0.0)
        self.assertEqual(len(self.calls), 1)

    def test_no_vote_with_two_alive(self):
        for n in self.game.nations:
            if n not in (self.larger, self.smaller):
                n.alive = False
        self._vote(0.0)
        self.assertEqual(self.calls, [])

    def test_vote_chance_is_one_percent(self):
        self.assertEqual(constants.UNION_VOTE_CHANCE, 0.01)
        self.assertIs(ai.UNION_VOTE_CHANCE, constants.UNION_VOTE_CHANCE)

    def test_roll_above_vote_chance_skips(self):
        self._vote(constants.UNION_VOTE_CHANCE + 0.001)
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()
