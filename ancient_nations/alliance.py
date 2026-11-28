"""
alliance.py – Named multi-party alliances (blocs) for Ancient Nations.

Ticket G / ISSUES.md #13:
  - A mutual clique of size >= 3 where every pair is allied at tier >= 2 for
    at least ALLIANCE_NAME_THRESHOLD consecutive turns receives a shared name
    drawn from data/alliance_names.json5.
  - Pairwise nation.allied_with stays the fast path; game.alliances is the
    authoritative naming and history record.
  - Dissolves on any pair break or member death; the name is retired.
  - When the exact same core nations reform a named bloc later, a rare roll
    (ALLIANCE_REVIVAL_CHANCE) recalls the old base name with the next unused
    revival prefix ("The New Iron Compact", etc.).
  - Uses its own RNG seeded from the world seed so naming never perturbs
    combat, AI, or world-event RNG. No combat or AI rebalance.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path

import constants
from loader import load_json5


_DATA = Path(__file__).parent / 'data'
_DEFAULT_BANK = load_json5(_DATA / 'alliance_names.json5')


def _nation_key(nation) -> tuple[int, int]:
    """Identity key that distinguishes a revived rebel slot from its predecessor."""
    return (nation.idx, nation.slot_revivals)


def _pair_key(k1: tuple[int, int], k2: tuple[int, int]):
    return (k1, k2) if k1 < k2 else (k2, k1)


def _maximal_cliques(adj: dict) -> list[set]:
    """Bron-Kerbosch maximal cliques over a small undirected graph."""
    cliques: list[set] = []

    def _bk(r: set, p: set, x: set):
        if not p and not x:
            cliques.append(set(r))
            return
        # Pivot: vertex in P U X with most neighbors in P
        u = max(p | x, key=lambda v: len(adj[v] & p))
        for v in list(p - adj[u]):
            _bk(r | {v}, p & adj[v], x & adj[v])
            p.remove(v)
            x.add(v)

    if adj:
        _bk(set(), set(adj.keys()), set())
    return cliques


@dataclass
class NamedAlliance:
    id: int
    name: str
    base_name: str
    members: list[str]
    member_keys: frozenset[tuple[int, int]]
    formed_turn: int
    dissolved_turn: int | None = None
    dissolved_reason: str | None = None
    breaker: str | None = None
    victim: str | None = None
    revived_from: int | None = None
    _member_names_by_key: dict[tuple[int, int], str] = field(default_factory=dict, repr=False)

    @property
    def active(self) -> bool:
        return self.dissolved_turn is None

    def to_dict(self) -> dict:
        return {
            'id':               self.id,
            'name':             self.name,
            'members':          list(self.members),
            'formed_turn':      self.formed_turn,
            'dissolved_turn':   self.dissolved_turn,
            'dissolved_reason': self.dissolved_reason,
            'breaker':          self.breaker,
            'victim':           self.victim,
            'revived_from':     self.revived_from,
        }


class AllianceTracker:
    """Tracks multi-party alliance cliques, names, dissolutions, and revivals."""

    MIN_MEMBERS = 3
    MIN_TIER    = 2

    def __init__(self, game, word_bank: dict | None = None):
        self.game = game
        bank = word_bank if word_bank is not None else _DEFAULT_BANK
        self._adjectives: list[str] = list(bank['adjectives'])
        self._nouns: list[str]      = list(bank['nouns'])
        self._unused_revival_prefixes: list[str] = list(bank.get('revival_prefixes', []))

        # Isolated RNG: deterministic per game seed, zero bleed into sim RNG.
        self._rng = random.Random(f"alliances:{game.world.seed}")

        self.alliances: list[NamedAlliance] = []
        self._pair_tier2_turns: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
        self._used_base_names: set[str] = set()
        # (pair_key) -> (reason, breaker_name, victim_name) recorded during the current turn
        self._recent_breaks: dict[tuple[tuple[int, int], tuple[int, int]], tuple[str, str, str]] = {}

    # ── hooks from AI / diplomacy ─────────────────────────────────────────

    def record_betrayal(self, breaker, victim) -> None:
        """Record a direct betrayal/war break so dissolution prose names the culprit."""
        pk = _pair_key(_nation_key(breaker), _nation_key(victim))
        self._recent_breaks[pk] = ('betrayal', breaker.name, victim.name)

    # ── queries ───────────────────────────────────────────────────────────

    def active_alliance_for(self, nation) -> NamedAlliance | None:
        """Return the active NamedAlliance containing `nation`, or None."""
        if not nation.alive:
            return None
        key = _nation_key(nation)
        for a in self.alliances:
            if a.active and key in a.member_keys:
                return a
        return None

    # ── per-turn update ───────────────────────────────────────────────────

    def tick(self, turn: int) -> None:
        """Update pair tier-2 streaks, dissolve broken blocs, and name qualifying cliques."""
        nations = self.game.nations
        living_by_key = {
            _nation_key(n): n for n in nations if n.alive
        }

        # 1. Update consecutive turns each living pair has held tier >= MIN_TIER.
        active_tier2_pairs = set()
        living_list = list(living_by_key.values())
        for i, u in enumerate(living_list):
            ku = _nation_key(u)
            for v in living_list[i + 1:]:
                if not (u.allied_with(v.idx) and v.allied_with(u.idx)):
                    continue
                tier = min(u.alliance_tier(v.idx), v.alliance_tier(u.idx))
                if tier >= self.MIN_TIER:
                    pk = _pair_key(ku, _nation_key(v))
                    active_tier2_pairs.add(pk)
                    self._pair_tier2_turns[pk] = self._pair_tier2_turns.get(pk, 0) + 1

        for pk in list(self._pair_tier2_turns):
            if pk not in active_tier2_pairs:
                del self._pair_tier2_turns[pk]

        # 2. Check active named alliances for dissolution.
        for a in self.alliances:
            if not a.active:
                continue
            reason, breaker, victim = self._check_dissolution(a, living_by_key)
            if reason is not None:
                a.dissolved_turn   = turn
                a.dissolved_reason = reason
                a.breaker          = breaker
                a.victim           = victim
                self._log_dissolution(a, turn)

        # 3. Form new named alliances among nations not already in an active bloc.
        threshold = constants.ALLIANCE_NAME_THRESHOLD
        busy_keys = set()
        for a in self.alliances:
            if a.active:
                busy_keys.update(a.member_keys)

        adj: dict[tuple[int, int], set[tuple[int, int]]] = {}
        for (k1, k2), streak in self._pair_tier2_turns.items():
            if streak < threshold:
                continue
            if k1 in busy_keys or k2 in busy_keys:
                continue
            adj.setdefault(k1, set()).add(k2)
            adj.setdefault(k2, set()).add(k1)

        cliques = [c for c in _maximal_cliques(adj) if len(c) >= self.MIN_MEMBERS]
        # Largest clique first; deterministic tie-break by sorted member keys.
        cliques.sort(key=lambda c: (-len(c), sorted(c)))

        for clique in cliques:
            if clique & busy_keys:
                continue
            self._form_named_alliance(frozenset(clique), living_by_key, turn)
            busy_keys.update(clique)

        # 4. Clear per-turn break hints.
        self._recent_breaks.clear()

    # ── internal helpers ──────────────────────────────────────────────────

    def _check_dissolution(
        self,
        alliance: NamedAlliance,
        living_by_key: dict,
    ) -> tuple[str | None, str | None, str | None]:
        """Return (reason, breaker, victim) if any member fell or any pair broke."""
        nations = self.game.nations

        # First: did any member die or get replaced by a slot revival?
        for key in sorted(alliance.member_keys):
            if key not in living_by_key:
                idx, rev = key
                slot = nations[idx]
                former_name = alliance._member_names_by_key.get(key, slot.name)
                if slot.slot_revivals == rev and slot.absorbed_by:
                    return ('absorbed', former_name, slot.absorbed_by)
                return ('elimination', former_name, None)

        # Second: did any pair sever their alliance?
        keys = sorted(alliance.member_keys)
        for i, k1 in enumerate(keys):
            u = living_by_key[k1]
            for k2 in keys[i + 1:]:
                v = living_by_key[k2]
                if u.allied_with(v.idx) and v.allied_with(u.idx):
                    continue
                pk = _pair_key(k1, k2)
                if pk in self._recent_breaks:
                    return self._recent_breaks[pk]
                if u.at_war_with(v.idx) or v.at_war_with(u.idx):
                    if u.betrayed_turns > v.betrayed_turns:
                        return ('betrayal', u.name, v.name)
                    if v.betrayed_turns > u.betrayed_turns:
                        return ('betrayal', v.name, u.name)
                    return ('war', u.name, v.name)
                return ('break', u.name, v.name)

        return (None, None, None)

    def _form_named_alliance(
        self,
        member_keys: frozenset[tuple[int, int]],
        living_by_key: dict,
        turn: int,
    ) -> NamedAlliance:
        names_by_key = {k: living_by_key[k].name for k in member_keys}
        members = sorted(names_by_key.values())

        revived_from = None
        name = None
        base_name = None

        # Rare revival check: exact same core nations previously held a named alliance.
        prior = None
        for prev in reversed(self.alliances):
            if not prev.active and prev.member_keys == member_keys:
                prior = prev
                break

        if (
            prior is not None
            and self._unused_revival_prefixes
            and self._rng.random() < constants.ALLIANCE_REVIVAL_CHANCE
        ):
            prefix = self._unused_revival_prefixes.pop(0)
            base_name = prior.base_name
            name = f"The {prefix} {base_name}"
            revived_from = prior.id
        else:
            base_name = self._pick_fresh_base_name()
            name = f"The {base_name}"

        alliance = NamedAlliance(
            id=len(self.alliances),
            name=name,
            base_name=base_name,
            members=members,
            member_keys=member_keys,
            formed_turn=turn,
            revived_from=revived_from,
            _member_names_by_key=names_by_key,
        )
        self.alliances.append(alliance)
        self._log_formation(alliance, turn)
        return alliance

    def _pick_fresh_base_name(self) -> str:
        """Pick an unused '<Adjective> <Noun>' pair deterministically via self._rng."""
        for _ in range(300):
            base = f"{self._rng.choice(self._adjectives)} {self._rng.choice(self._nouns)}"
            if base not in self._used_base_names:
                self._used_base_names.add(base)
                return base
        # Exhaustive deterministic fallback if the bank is ever saturated.
        for adj in self._adjectives:
            for noun in self._nouns:
                base = f"{adj} {noun}"
                if base not in self._used_base_names:
                    self._used_base_names.add(base)
                    return base
        base = f"Compact {len(self._used_base_names) + 1}"
        self._used_base_names.add(base)
        return base

    def _log_formation(self, alliance: NamedAlliance, turn: int) -> None:
        roster = ', '.join(alliance.members)
        if alliance.revived_from is not None:
            msg = f"[BLOC] {roster} revive {alliance.name}!"
        else:
            msg = f"[BLOC] {roster} form {alliance.name}!"
        self.game.log(turn, msg, -1)

    def _log_dissolution(self, alliance: NamedAlliance, turn: int) -> None:
        if alliance.dissolved_reason == 'betrayal' and alliance.breaker and alliance.victim:
            msg = (
                f"[BLOC] {alliance.breaker} shatters {alliance.name} "
                f"by betraying {alliance.victim}!"
            )
        elif alliance.dissolved_reason == 'absorbed' and alliance.breaker and alliance.victim:
            msg = (
                f"[BLOC] {alliance.name} dissolves after {alliance.breaker} "
                f"is absorbed by {alliance.victim}."
            )
        elif alliance.dissolved_reason == 'elimination' and alliance.breaker:
            msg = f"[BLOC] {alliance.name} dissolves with the fall of {alliance.breaker}."
        else:
            msg = f"[BLOC] {alliance.name} dissolves."
        self.game.log(turn, msg, -1)
