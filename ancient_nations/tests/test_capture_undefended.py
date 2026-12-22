"""
Armies take undefended enemy tiles (Vellum's ruling, 2026-12-18).

An army stepping onto a tile with no other army takes it if the owner is at war
with the army's nation. Neutral tiles and tiles of nations at peace stay as they
are (94feb1e still holds for neutral land). _find_attack_target no longer picks
the tile the army is standing on; before, an army on an enemy tile could target
its own position, get an empty path and sit there.

Run from ancient_nations/:
    uv run python -m unittest tests.test_capture_undefended -v
"""

import unittest
from unittest import mock

from engine import GameSession
from entities import Army


class _Fixture(unittest.TestCase):

    def setUp(self):
        self.game = GameSession(seed=1).game
        self.a, self.b, self.c = self.game.nations[:3]
        self.ai = self.game.ai[self.a.idx]
        start = next(iter(self.a.tiles))
        self.army = Army(*start, self.a.idx, level=3)
        self.a.armies.append(self.army)
        self.game.world.t(*start).armies.append(self.army)

    def _war(self, other):
        self.a.declare_war(other.idx, self.game.turn)
        other.declare_war(self.a.idx, self.game.turn)

    def _empty_tile(self, owner):
        for row in self.game.world.tiles:
            for t in row:
                if t.is_land() and t.owner == owner and not t.armies and not t.town:
                    return t
        self.fail(f'no empty tile owned by {owner}')

    def _step(self, tile):
        self.ai._step_army(self.army, tile.x, tile.y, self.game.turn)


class TestCaptureOnStep(_Fixture):

    def test_takes_undefended_tile_of_enemy(self):
        self._war(self.b)
        t = self._empty_tile(self.b.idx)
        self._step(t)
        self.assertEqual(t.owner, self.a.idx)
        self.assertIn((t.x, t.y), self.a.tiles)
        self.assertNotIn((t.x, t.y), self.b.tiles)

    def test_leaves_neutral_tile(self):
        t = self._empty_tile(-1)
        self._step(t)
        self.assertEqual(t.owner, -1)
        self.assertNotIn((t.x, t.y), self.a.tiles)

    def test_leaves_tile_of_nation_at_peace(self):
        self.assertFalse(self.a.at_war_with(self.c.idx))
        t = self._empty_tile(self.c.idx)
        self._step(t)
        self.assertEqual(t.owner, self.c.idx)
        self.assertIn((t.x, t.y), self.c.tiles)

    def test_army_ends_on_the_tile(self):
        self._war(self.b)
        t = self._empty_tile(self.b.idx)
        self._step(t)
        self.assertEqual((self.army.x, self.army.y), (t.x, t.y))
        self.assertIn(self.army, t.armies)


class TestAttackTargetSkipsOwnPosition(_Fixture):

    def test_does_not_target_the_tile_it_stands_on(self):
        self._war(self.b)
        here = self._empty_tile(self.b.idx)
        self.army.x, self.army.y = here.x, here.y
        with mock.patch.object(self.game.world, 'tiles_in_radius', return_value=[here]):
            self.assertIsNone(self.ai._find_attack_target(self.army))

    def test_still_targets_other_enemy_tiles(self):
        self._war(self.b)
        here = self._empty_tile(self.b.idx)
        there = next(t for row in self.game.world.tiles for t in row
                     if t.is_land() and t.owner == self.b.idx and t is not here)
        self.army.x, self.army.y = here.x, here.y
        with mock.patch.object(self.game.world, 'tiles_in_radius', return_value=[here, there]):
            self.assertEqual(self.ai._find_attack_target(self.army), (there.x, there.y))


if __name__ == '__main__':
    unittest.main()
