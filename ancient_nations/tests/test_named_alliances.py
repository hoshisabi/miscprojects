"""
Ticket G — Named multi-party alliances / blocs (ISSUES.md #13).

Pin rules, derive facts:
  - Clique size >= 3 with every pair mutually allied at tier >= 2 for
    ALLIANCE_NAME_THRESHOLD consecutive turns gets a shared name.
  - Pair treaties (size 2) never get a named bloc regardless of age.
  - Dissolves on any pair break, betrayal, war, elimination, or absorption;
    the name is retired.
  - Same core nations reforming later can roll a rare revival prefix
    ("New", "Reborn", "Restored", "Second", "Renewed") consumed in order
    without repeating; a revived rebel slot in the same index is NOT the
    same core nation.
  - Snapshot, stream, summary, `query --alliances`, and narrative prose all
    expose named blocs cleanly.
  - Naming uses an isolated RNG so sim state is untouched.

Run from ancient_nations/:
    uv run python -m unittest tests.test_named_alliances -v
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import constants        # noqa: E402
import narrative        # noqa: E402
import snapshot         # noqa: E402
from alliance import AllianceTracker  # noqa: E402
from game import Game                 # noqa: E402
from nation import DiplomaticStatus   # noqa: E402

CLI = ROOT / 'cli.py'
PYTHON = sys.executable


def _run_cli(*args):
    r = subprocess.run([PYTHON, str(CLI)] + list(args), capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def _ally_clique(game, indices, age=None):
    """Form mutual alliances among every pair in `indices` at the given age."""
    if age is None:
        age = constants.ALLIANCE_TIER_AGES[2]
    for i, a in enumerate(indices):
        na = game.nations[a]
        for b in indices[i + 1:]:
            nb = game.nations[b]
            na.diplomacy[b] = DiplomaticStatus.ALLIANCE
            nb.diplomacy[a] = DiplomaticStatus.ALLIANCE
            na.alliance_age[b] = age
            nb.alliance_age[a] = age


def _tick_tracker(game, n_turns, start_turn=None):
    """Advance only game.turn and alliance_tracker.tick without running AI."""
    if start_turn is not None:
        game.turn = start_turn - 1
    for _ in range(n_turns):
        game.turn += 1
        game.alliance_tracker.tick(game.turn)


class TestNamedAllianceRules(unittest.TestCase):
    """Direct unit tests on AllianceTracker over a real Game without AI noise."""

    def setUp(self):
        self.game = Game(seed=42, num_nations=6)

    def test_pair_treaty_never_gets_named(self):
        """no-rename-on-pair-treaty: a 2-nation tier-4 alliance never becomes a bloc."""
        _ally_clique(self.game, [0, 1], age=constants.ALLIANCE_TIER_AGES[-1])
        _tick_tracker(self.game, constants.ALLIANCE_NAME_THRESHOLD + 60)

        self.assertEqual(self.game.alliances, [])
        self.assertIsNone(self.game.alliance_tracker.active_alliance_for(self.game.nations[0]))
        self.assertIsNone(self.game.alliance_tracker.active_alliance_for(self.game.nations[1]))

    def test_clique_of_three_below_tier_2_not_named(self):
        """A 3-nation clique stuck at tier 1 never accumulates tier-2 turns."""
        tier1_age = constants.ALLIANCE_TIER_AGES[1]
        _ally_clique(self.game, [0, 1, 2], age=tier1_age)
        _tick_tracker(self.game, constants.ALLIANCE_NAME_THRESHOLD + 20)

        self.assertEqual(self.game.alliances, [])

    def test_clique_of_three_named_at_exact_threshold(self):
        """A 3-nation tier-2 clique stays unnamed for threshold-1 turns, then forms."""
        thresh = constants.ALLIANCE_NAME_THRESHOLD
        _ally_clique(self.game, [0, 1, 2])

        _tick_tracker(self.game, thresh - 1)
        self.assertEqual(self.game.alliances, [])

        _tick_tracker(self.game, 1)
        self.assertEqual(len(self.game.alliances), 1)
        bloc = self.game.alliances[0]
        self.assertTrue(bloc.active)
        self.assertEqual(bloc.formed_turn, thresh)
        self.assertIsNone(bloc.dissolved_turn)
        self.assertTrue(bloc.name.startswith('The '))
        expected_members = sorted(self.game.nations[i].name for i in (0, 1, 2))
        self.assertEqual(bloc.members, expected_members)

        for i in (0, 1, 2):
            self.assertIs(self.game.alliance_tracker.active_alliance_for(self.game.nations[i]), bloc)
        for i in (3, 4, 5):
            self.assertIsNone(self.game.alliance_tracker.active_alliance_for(self.game.nations[i]))

        # Snapshot and stream rows expose the active bloc name.
        snap = snapshot.game_summary(self.game)
        self.assertEqual(len(snap['alliances']), 1)
        self.assertEqual(snap['alliances'][0]['name'], bloc.name)
        by_name = {n['name']: n for n in snap['nations']}
        for m in expected_members:
            self.assertEqual(by_name[m]['alliance'], bloc.name)
        tsnap = snapshot.turn_summary(self.game)
        t_by_name = {n['name']: n for n in tsnap['nations']}
        for m in expected_members:
            self.assertEqual(t_by_name[m]['alliance'], bloc.name)

    def test_four_nation_clique_forms_one_maximal_bloc(self):
        """A 4-clique creates a single 4-member bloc, not four overlapping 3-cliques."""
        _ally_clique(self.game, [0, 1, 2, 3])
        _tick_tracker(self.game, constants.ALLIANCE_NAME_THRESHOLD)

        self.assertEqual(len(self.game.alliances), 1)
        self.assertEqual(len(self.game.alliances[0].members), 4)

    def test_dissolution_on_betrayal_retires_name_and_records_culprit(self):
        """When one member betrays another, the bloc dissolves with breaker/victim."""
        _ally_clique(self.game, [0, 1, 2])
        _tick_tracker(self.game, constants.ALLIANCE_NAME_THRESHOLD)
        bloc = self.game.alliances[0]

        n0, n1 = self.game.nations[0], self.game.nations[1]
        self.game.alliance_tracker.record_betrayal(n0, n1)
        n0.break_alliance(n1.idx, betrayal=True)
        n1.break_alliance(n0.idx, betrayal=False)
        n0.declare_war(n1.idx, self.game.turn + 1)
        n1.declare_war(n0.idx, self.game.turn + 1)

        _tick_tracker(self.game, 1)
        self.assertFalse(bloc.active)
        self.assertEqual(bloc.dissolved_turn, self.game.turn)
        self.assertEqual(bloc.dissolved_reason, 'betrayal')
        self.assertEqual(bloc.breaker, n0.name)
        self.assertEqual(bloc.victim, n1.name)
        for i in (0, 1, 2):
            self.assertIsNone(self.game.alliance_tracker.active_alliance_for(self.game.nations[i]))

    def test_dissolution_on_mutual_break(self):
        """A non-war break (e.g. divided loyalty) dissolves the bloc cleanly."""
        _ally_clique(self.game, [0, 1, 2])
        _tick_tracker(self.game, constants.ALLIANCE_NAME_THRESHOLD)
        bloc = self.game.alliances[0]

        self.game.nations[1].break_alliance(2, betrayal=False)
        self.game.nations[2].break_alliance(1, betrayal=False)
        _tick_tracker(self.game, 1)

        self.assertFalse(bloc.active)
        self.assertEqual(bloc.dissolved_reason, 'break')

    def test_dissolution_on_elimination_and_absorption(self):
        """Eliminating or absorbing a member dissolves the named alliance."""
        _ally_clique(self.game, [0, 1, 2])
        _tick_tracker(self.game, constants.ALLIANCE_NAME_THRESHOLD)
        bloc = self.game.alliances[0]

        n2 = self.game.nations[2]
        n2.alive = False
        n2.death_turn = self.game.turn + 1
        n2.absorbed_by = self.game.nations[3].name
        self.game._clear_diplomacy(n2)
        _tick_tracker(self.game, 1)

        self.assertFalse(bloc.active)
        self.assertEqual(bloc.dissolved_reason, 'absorbed')
        self.assertEqual(bloc.breaker, n2.name)
        self.assertEqual(bloc.victim, self.game.nations[3].name)

    def test_reformed_clique_retires_old_name_when_revival_does_not_roll(self):
        """Without a revival roll, reforming the same clique gets a brand-new name."""
        with mock.patch.object(constants, 'ALLIANCE_REVIVAL_CHANCE', 0.0), \
             mock.patch.object(constants, 'ALLIANCE_NAME_THRESHOLD', 5):
            _ally_clique(self.game, [0, 1, 2])
            _tick_tracker(self.game, 5)
            first = self.game.alliances[0]

            # Break and reform
            self.game.nations[0].break_alliance(1, betrayal=False)
            self.game.nations[1].break_alliance(0, betrayal=False)
            _tick_tracker(self.game, 1)
            self.assertFalse(first.active)

            _ally_clique(self.game, [0, 1, 2])
            _tick_tracker(self.game, 5)
            self.assertEqual(len(self.game.alliances), 2)
            second = self.game.alliances[1]
            self.assertNotEqual(second.name, first.name)
            self.assertIsNone(second.revived_from)

    def test_rare_revival_consumes_prefixes_in_order_without_repeats(self):
        """When revival triggers, prefixes consume in order until exhausted, then fresh."""
        with mock.patch.object(constants, 'ALLIANCE_REVIVAL_CHANCE', 1.0), \
             mock.patch.object(constants, 'ALLIANCE_NAME_THRESHOLD', 3):
            _ally_clique(self.game, [0, 1, 2])
            _tick_tracker(self.game, 3)
            orig = self.game.alliances[0]
            base = orig.base_name

            expected_prefixes = ['New', 'Reborn', 'Restored', 'Second', 'Renewed']
            for pref in expected_prefixes:
                self.game.nations[0].break_alliance(1, betrayal=False)
                self.game.nations[1].break_alliance(0, betrayal=False)
                _tick_tracker(self.game, 1)
                _ally_clique(self.game, [0, 1, 2])
                _tick_tracker(self.game, 3)
                latest = self.game.alliances[-1]
                self.assertEqual(latest.name, f"The {pref} {base}")
                self.assertIsNotNone(latest.revived_from)

            # Prefixes exhausted — next reformation gets a fresh unused name.
            self.game.nations[0].break_alliance(1, betrayal=False)
            self.game.nations[1].break_alliance(0, betrayal=False)
            _tick_tracker(self.game, 1)
            _ally_clique(self.game, [0, 1, 2])
            _tick_tracker(self.game, 3)
            after = self.game.alliances[-1]
            self.assertIsNone(after.revived_from)
            self.assertNotEqual(after.base_name, base)

    def test_revived_rebel_slot_is_not_treated_as_same_core_member(self):
        """If slot 2 dies and revives as a rebel, allying (0,1,2) is a NEW bloc, not a revival."""
        with mock.patch.object(constants, 'ALLIANCE_REVIVAL_CHANCE', 1.0), \
             mock.patch.object(constants, 'ALLIANCE_NAME_THRESHOLD', 3):
            _ally_clique(self.game, [0, 1, 2])
            _tick_tracker(self.game, 3)
            first = self.game.alliances[0]

            # Simulate slot 2 dying and reviving with incremented slot_revivals
            n2 = self.game.nations[2]
            n2.alive = False
            self.game._clear_diplomacy(n2)
            _tick_tracker(self.game, 1)
            self.assertFalse(first.active)

            n2.alive = True
            n2.slot_revivals += 1
            n2.name = 'Rebelia'
            _ally_clique(self.game, [0, 1, 2])
            _tick_tracker(self.game, 3)

            second = self.game.alliances[1]
            self.assertIsNone(second.revived_from)
            self.assertIn('Rebelia', second.members)

    def test_naming_is_deterministic_per_seed_and_isolated_from_global_rng(self):
        """Two runs on the same seed produce the exact same bloc name even if global RNG diverges."""
        import random
        g1 = Game(seed=77, num_nations=6)
        g2 = Game(seed=77, num_nations=6)

        _ally_clique(g1, [0, 1, 2])
        _ally_clique(g2, [0, 1, 2])

        # Perturb global random heavily before g2 names its bloc
        for _ in range(100):
            random.random()

        _tick_tracker(g1, constants.ALLIANCE_NAME_THRESHOLD)
        _tick_tracker(g2, constants.ALLIANCE_NAME_THRESHOLD)
        self.assertEqual(g1.alliances[0].name, g2.alliances[0].name)


class TestNamedAllianceNarrative(unittest.TestCase):
    """Synthetic wording tests for named alliances in chronicle and chapters."""

    def _state(self, alliances, nations=None, turn=120):
        if nations is None:
            nations = [
                {'name': 'Cyrara', 'trait': 'Diplomat', 'alive': True,
                 'territory': 300, 'population': 5000, 'towns': [{'name': 'Cyr'}],
                 'capital': 'Cyr', 'wars_with': [], 'allied_with': ['Holium', 'Velanus'],
                 'alliance': 'The Iron Compact',
                 'founding_turn': 0, 'founding_capital': 'Cyr', 'founding_towns': 1,
                 'death_turn': None, 'absorbed_by': None},
                {'name': 'Holium', 'trait': 'Builder', 'alive': True,
                 'territory': 200, 'population': 3000, 'towns': [{'name': 'Hol'}],
                 'capital': 'Hol', 'wars_with': [], 'allied_with': ['Cyrara', 'Velanus'],
                 'alliance': 'The Iron Compact',
                 'founding_turn': 0, 'founding_capital': 'Hol', 'founding_towns': 1,
                 'death_turn': None, 'absorbed_by': None},
                {'name': 'Velanus', 'trait': 'Merchant', 'alive': True,
                 'territory': 150, 'population': 2000, 'towns': [{'name': 'Vel'}],
                 'capital': 'Vel', 'wars_with': [], 'allied_with': ['Cyrara', 'Holium'],
                 'alliance': 'The Iron Compact',
                 'founding_turn': 0, 'founding_capital': 'Vel', 'founding_towns': 1,
                 'death_turn': None, 'absorbed_by': None},
            ]
        return {
            'turn': turn, 'seed': 42, 'map_size': 100,
            'nations': nations, 'alliances': alliances,
            'events': [], 'battles': [],
            'resource_values': {'Food': 1.0, 'Wood': 1.0, 'Metal': 1.0, 'Gold': 1.0},
            'territory_log': [{'turn': 100, 'territory': {'Cyrara': 300, 'Holium': 200, 'Velanus': 150}}],
            'logs': [],
        }

    def test_formation_and_betrayal_appear_in_chronicle(self):
        alliances = [{
            'id': 0, 'name': 'The Iron Compact',
            'members': ['Cyrara', 'Holium', 'Velanus'],
            'formed_turn': 40, 'dissolved_turn': 85,
            'dissolved_reason': 'betrayal', 'breaker': 'Cyrara', 'victim': 'Holium',
            'revived_from': None,
        }]
        text = narrative.render(self._state(alliances))
        self.assertIn('Cyrara, Holium, and Velanus bound themselves into The Iron Compact in turn 40.', text)
        self.assertIn('Cyrara shattered The Iron Compact in turn 85, turning on Holium.', text)
        self.assertIn('The Iron Compact (Cyrara, Holium, and Velanus) endured 45 turns (turns 40–85).', text)

    def test_revival_and_active_standing_appear_in_chronicle(self):
        alliances = [{
            'id': 1, 'name': 'The New Iron Compact',
            'members': ['Cyrara', 'Holium', 'Velanus'],
            'formed_turn': 90, 'dissolved_turn': None,
            'dissolved_reason': None, 'breaker': None, 'victim': None,
            'revived_from': 0,
        }]
        st = self._state(alliances)
        for n in st['nations']:
            n['alliance'] = 'The New Iron Compact'
        text = narrative.render(st)
        self.assertIn('Cyrara, Holium, and Velanus revived the old standard as The New Iron Compact in turn 90.', text)
        self.assertIn('of The New Iron Compact', text)
        self.assertIn('The New Iron Compact (Cyrara, Holium, and Velanus) endured 30 turns through game end.', text)

    def test_render_span_includes_alliances_in_window_only(self):
        alliances = [
            {'id': 0, 'name': 'The Iron Compact', 'members': ['Cyrara', 'Holium', 'Velanus'],
             'formed_turn': 20, 'dissolved_turn': 30,
             'dissolved_reason': 'break', 'breaker': 'Cyrara', 'victim': 'Holium', 'revived_from': None},
            {'id': 1, 'name': 'The Golden League', 'members': ['Cyrara', 'Holium', 'Velanus'],
             'formed_turn': 75, 'dissolved_turn': None,
             'dissolved_reason': None, 'breaker': None, 'victim': None, 'revived_from': None},
        ]
        chapter = narrative.render_span(self._state(alliances), 51, 100)
        self.assertIn('The Golden League', chapter)
        self.assertNotIn('The Iron Compact', chapter)


class TestNamedAllianceCLI(unittest.TestCase):
    """Cheap CLI subprocess checks for --alliances and error validation."""

    def test_query_alliances_returns_valid_json(self):
        rc, out, err = _run_cli('query', '--seed', '1', '--turns', '10', '--no-events', '--alliances')
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertEqual(data['turn'], 10)
        self.assertIsInstance(data['alliances'], list)

    def test_query_alliances_rejects_narrative_format_before_sim(self):
        rc, out, _ = _run_cli('query', '--seed', '1', '--turns', '500', '--alliances',
                              '--from', '1', '--to', '50', '--format', 'narrative')
        self.assertNotEqual(rc, 0)
        self.assertIn('error', json.loads(out))

    def test_run_snapshot_exposes_alliances_and_nation_alliance_field(self):
        rc, out, err = _run_cli('run', '--seed', '1', '--turns', '10', '--no-events')
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertIn('alliances', data)
        self.assertIsInstance(data['alliances'], list)
        for n in data['nations']:
            self.assertIn('alliance', n)

    def test_query_nation_includes_allied_with_and_alliance(self):
        rc, out, err = _run_cli('query', '--seed', '1', '--turns', '10', '--no-events', '--nation', 'a')
        self.assertEqual(rc, 0, err)
        data = json.loads(out)
        self.assertIn('allied_with', data)
        self.assertIn('alliance', data)

    def test_summary_mentions_named_alliance_when_present(self):
        import io
        import argparse
        import cli

        game = Game(seed=42, num_nations=6)
        _ally_clique(game, [0, 1, 2])
        _tick_tracker(game, constants.ALLIANCE_NAME_THRESHOLD)
        bloc = game.alliances[0]

        class _StubSession:
            def __init__(self, g):
                self.game = g
            def run_turns(self, _n):
                pass
            def snapshot(self, log_limit=50):
                return snapshot.game_summary(self.game, log_limit=log_limit)

        args = argparse.Namespace(seed=42, turns=0, nations=6, pretty=False, no_events=True)
        buf = io.StringIO()
        with mock.patch.object(cli, '_open_session', return_value=_StubSession(game)), \
             mock.patch.object(sys, 'stdout', buf):
            cli.cmd_summary(args)
        text = buf.getvalue()
        self.assertIn('Alliances:', text)
        self.assertIn(bloc.name, text)
        self.assertIn(f'of {bloc.name}', text)


if __name__ == '__main__':
    unittest.main()
