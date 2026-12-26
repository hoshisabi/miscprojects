"""Raiders in battle records are named as raiders, whichever side they're on.

Run from ancient_nations/:
    uv run python -m unittest tests.test_raider_labels
"""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from engine import GameSession
from entities import Army, Battle
from renderer import Renderer
from snapshot import battle_dict

NAMES = ['Alpha', 'Beta', 'Carius']
RAIDERS = 'Frontier raiders'


def raider(x=0, y=0):
    a = Army(x, y, -1, level=1)
    a.frontier_raider = True
    return a


def battle(atk, dfn, winner, def_army):
    return Battle(1, 0, 0, atk, dfn, None, def_army, winner, 0, 1)


class TestBattleLabels(unittest.TestCase):
    def test_raider_defender_loses(self):
        d = battle_dict(battle(0, -1, 0, raider()), NAMES)
        self.assertEqual((d['attacker'], d['defender'], d['winner']),
                         ('Alpha', RAIDERS, 'Alpha'))

    def test_raider_defender_wins(self):
        d = battle_dict(battle(0, -1, -1, raider()), NAMES)
        self.assertEqual((d['defender'], d['winner']), (RAIDERS, RAIDERS))

    def test_raider_attacker(self):
        b = battle(-1, 1, -1, Army(0, 0, 1, level=1))
        self.assertEqual(b.labels(NAMES), (RAIDERS, 'Beta', RAIDERS))

    def test_empty_neutral_tile_stays_neutral(self):
        b = battle(0, -1, 0, None)
        self.assertEqual(b.labels(NAMES), ('Alpha', 'Neutral', 'Alpha'))

    def test_summary_names_raider_defender(self):
        s = battle(0, -1, 0, raider()).summary(NAMES)
        self.assertIn(RAIDERS, s)
        self.assertNotIn('Neutral', s)


class TestLabelsInGame(unittest.TestCase):
    def setUp(self):
        self.session = GameSession(seed=1, num_nations=4)
        self.g = self.session.game
        self.last = self.g.nations[-1].name

    def test_nation_attacks_raider(self):
        random.seed(1)
        tile = self.g.world.t(5, 5)
        _, b = self.g.combat.resolve(Army(5, 4, 0, level=1), raider(5, 5), tile, 1)
        d = battle_dict(b, [n.name for n in self.g.nations])
        self.assertEqual(d['defender'], RAIDERS)

    def test_battle_log_screen(self):
        self.g.battles[:] = [
            battle(-1, 0, -1, Army(0, 0, 0, level=1)),
            battle(0, -1, 0, raider()),
        ]
        r = Renderer(self.session)
        r._buf = []
        r._render_battles()
        rows = [line for line in r._buf if ' T    1' in line]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIn('Raiders', row)
            self.assertIn(self.g.nations[0].name, row)
            self.assertNotIn(self.last, row)
            self.assertNotIn('Neutral', row)

    def test_tile_info(self):
        self.g.world.t(5, 5).armies = [raider(5, 5)]
        army = [s for s in self.g.tile_info(5, 5) if 'Army L' in s]
        self.assertEqual(len(army), 1)
        self.assertIn(f'[{RAIDERS}]', army[0])


if __name__ == '__main__':
    unittest.main()
