"""
cli.py – Headless CLI / API for Ancient Nations.

Designed to be consumed programmatically (e.g. by Claude) via JSON output.

Usage
-----
  python cli.py run   --seed 42 --turns 200
  python cli.py run   --seed 42 --turns 200 --format narrative   # prose chronicle on stdout
  python cli.py run   --seed 42 --turns 200 --no-events
  python cli.py run   --seed 42 --turns 200 --log-limit 200
  python cli.py query --seed 42 --turns 100 --tile 45,32
  python cli.py query --seed 42 --turns 100 --nation Romanus
  python cli.py query --seed 42 --turns 100 --region 3,4
  python cli.py query --seed 42 --turns 800 --events --from 600   # events with turn >= 600
  python cli.py query --seed 42 --turns 800 --events --from 400 --to 600  # 400 <= turn <= 600
  python cli.py query --seed 42 --turns 800 --from 400 --to 600 --format narrative  # prose chapter
  python cli.py stream --seed 42 --turns 50            # NDJSON one line per turn
  python cli.py stream --seed 42 --turns 200 --from 150 --to 180  # emit turns 150–180
  python cli.py battles --seed 42 --turns 200
  python cli.py map    --seed 42              # ASCII map: no turns simulated unless --turns set

`run` defaults to JSON; use `--format narrative` for plain-text chronicle output.
Other commands write JSON (or NDJSON for `stream`) to stdout unless noted.
Pass `--pretty` for human-readable indented JSON where JSON applies.
"""

import argparse
import json
import sys
import math
from engine import GameSession
from constants import *
from snapshot import army_dict, battle_dict, nation_dict, tile_dict
from events import is_notable
from narrative import approx_pop


# ── Session helper ────────────────────────────────────────────────────────────

def _open_session(args) -> GameSession:
    s = GameSession(seed=args.seed, num_nations=args.nations)
    if getattr(args, 'no_events', False):
        s.disable_random_events()
    return s


def _turn_bounds(args):
    """Inclusive output window. None is unbounded on that side.

    Does not shorten the simulation: --turns is still how long the game runs.
    Exits before any sim work if --to is earlier than --from.
    """
    lo = getattr(args, 'from_turn', None)
    hi = getattr(args, 'to_turn', None)
    if lo is not None and hi is not None and hi < lo:
        _error({'error': f'--to {hi} is before --from {lo}'}, getattr(args, 'pretty', False))
    return lo, hi


def _turn_in_window(turn, lo, hi) -> bool:
    if lo is not None and turn < lo:
        return False
    if hi is not None and turn > hi:
        return False
    return True


# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_run(args):
    """Run N turns and print final state summary."""
    s = _open_session(args)
    s.run_turns(args.turns)
    g = s.game

    log_limit = max(1, min(args.log_limit, min(10_000, LOG_MAX)))
    out = s.snapshot(log_limit=log_limit)
    out['battles'] = [battle_dict(b, [n.name for n in g.nations]) for b in g.battles]

    if getattr(args, 'format', 'json') == 'narrative':
        import narrative
        sys.stdout.write(narrative.render(out) + '\n')
    else:
        _print(out, args.pretty)


def _narrative_window(args, from_turn, to_turn):
    """Window for `query --format narrative`, checked before any sim work.

    Needs at least one bound; the missing side is turn 1 or --turns. Only the
    default query narrates, so a --tile/--nation/--region/--events selector
    is an error rather than silently ignored.
    """
    pretty = args.pretty
    if args.tile or args.nation or args.region or args.events or args.alliances:
        _error({'error': '--format narrative only applies to the default query'}, pretty)
    if from_turn is None and to_turn is None:
        _error({'error': '--format narrative needs --from and/or --to'}, pretty)
    lo = from_turn if from_turn is not None else 1
    hi = to_turn if to_turn is not None else args.turns
    if hi > args.turns:
        _error({'error': f'--to {hi} is after --turns {args.turns}'}, pretty)
    if hi < lo:
        _error({'error': f'turn window {lo}–{hi} is empty'}, pretty)
    return lo, hi


def cmd_query(args):
    """Query specific aspect of game state after N turns."""
    from_turn, to_turn = _turn_bounds(args)
    narrate = getattr(args, 'format', 'json') == 'narrative'
    if narrate:
        lo, hi = _narrative_window(args, from_turn, to_turn)
    s = _open_session(args)
    s.run_turns(args.turns)
    g = s.game

    if narrate:
        import narrative
        out = s.snapshot()
        out['battles'] = [battle_dict(b, [n.name for n in g.nations]) for b in g.battles]
        sys.stdout.write(narrative.render_span(out, lo, hi) + '\n')

    elif args.tile:
        x, y = map(int, args.tile.split(','))
        if not g.world.in_bounds(x, y):
            _error({'error': f'Tile ({x},{y}) out of bounds'}, args.pretty)
            return
        _print(tile_dict(g.world.t(x, y), g), args.pretty)

    elif args.nation:
        match = [n for n in g.nations
                 if n.name.lower().startswith(args.nation.lower())]
        if not match:
            _error({'error': f'Nation "{args.nation}" not found'}, args.pretty)
            return
        n   = match[0]
        out = nation_dict(n, g.turn)
        out['wars_with'] = [o.name for o in g.nations
                            if o.idx != n.idx and n.at_war_with(o.idx)]
        out['allied_with'] = [o.name for o in g.nations
                              if o.idx != n.idx and n.allied_with(o.idx)]
        active_bloc = g.alliance_tracker.active_alliance_for(n)
        out['alliance'] = active_bloc.name if active_bloc else None
        # History arrays
        out['history'] = n.history
        # All armies
        out['army_details'] = [army_dict(a, [x.name for x in g.nations])
                                for a in n.armies if a.is_alive()]
        _print(out, args.pretty)

    elif args.region:
        ox, oy = map(int, args.region.split(','))
        if not (0 <= ox < OUTER_SIZE and 0 <= oy < OUTER_SIZE):
            _error({'error': f'Region ({ox},{oy}) out of bounds (0-{OUTER_SIZE-1})'}, args.pretty)
            return
        tiles = g.world.outer_region(ox, oy)
        # Summarise ownership
        owner_counts = {}
        terrain_counts = {}
        for t in tiles:
            owner = g.nations[t.owner].name if t.owner >= 0 else 'Neutral'
            owner_counts[owner] = owner_counts.get(owner, 0) + 1
            tn = TERRAIN_NAMES[t.terrain]
            terrain_counts[tn] = terrain_counts.get(tn, 0) + 1
        towns_in_region = [tile_dict(t, g) for t in tiles if t.town]
        armies_in_region = [army_dict(a, [n.name for n in g.nations])
                            for t in tiles for a in t.armies]
        _print({
            'region':          [ox, oy],
            'turn':            g.turn,
            'ownership':       owner_counts,
            'terrain_types':   terrain_counts,
            'towns':           towns_in_region,
            'armies':          armies_in_region,
            'tile_details':    [tile_dict(t, g) for t in tiles],
        }, args.pretty)

    elif args.events:
        ev = [e for e in g.events_history if _turn_in_window(e.turn, from_turn, to_turn)]
        _print({
            'turn':   g.turn,
            'events': [e.to_dict() for e in ev],
        }, args.pretty)

    elif args.alliances:
        al = [
            a for a in g.alliances
            if (to_turn is None or a.formed_turn <= to_turn)
            and (from_turn is None or a.dissolved_turn is None or a.dissolved_turn >= from_turn)
        ]
        _print({
            'turn':      g.turn,
            'alliances': [a.to_dict() for a in al],
        }, args.pretty)

    else:
        # Default: full summary. A window filters world events only, same as --from always did.
        out = s.snapshot()
        if from_turn is not None or to_turn is not None:
            out['events'] = [e for e in out['events'] if _turn_in_window(e['turn'], from_turn, to_turn)]
            out['events_total'] = len(out['events'])
        _print(out, args.pretty)


def cmd_stream(args):
    """Run turn by turn, emitting one JSON line per turn (NDJSON)."""
    from_turn, to_turn = _turn_bounds(args)
    s = _open_session(args)
    g = s.game
    only_notable = getattr(args, 'notable', False)
    for _ in range(args.turns):
        s.step()
        if not _turn_in_window(g.turn, from_turn, to_turn):
            continue
        snap = s.turn_snapshot()
        if only_notable and not _turn_is_notable(snap):
            continue
        line = json.dumps(snap)
        sys.stdout.write(line + '\n')
        sys.stdout.flush()


def _turn_is_notable(snap):
    """A turn is worth a session's attention if a notable event fired or a nation died."""
    if any(is_notable(e) for e in snap['events_this_turn']):
        return True
    return any(not n['alive'] and n.get('death_turn') == snap['turn'] for n in snap['nations'])


def cmd_battles(args):
    """Run N turns and print the full battle log."""
    s = _open_session(args)
    s.run_turns(args.turns)
    g = s.game

    nation_names = [n.name for n in g.nations]
    _print({
        'turn':    g.turn,
        'seed':    g.world.seed,
        'count':   len(g.battles),
        'battles': [battle_dict(b, nation_names) for b in g.battles],
    }, args.pretty)


def cmd_map(args):
    """Generate world and dump ASCII map + terrain/resource summary (no simulation)."""
    s = _open_session(args)
    s.run_turns(args.turns)
    g = s.game

    w  = g.world
    rows = []
    for y in range(0, MAP_SIZE, 2):     # sample every other row to compress
        row = ''
        for x in range(0, MAP_SIZE, 2): # sample every other col
            t = w.t(x, y)
            if t.owner >= 0:
                row += g.nations[t.owner].letter
            else:
                row += TERRAIN_CHARS[t.terrain]
        rows.append(row)

    # Terrain census
    terrain_counts = {}
    for y in range(MAP_SIZE):
        for x in range(MAP_SIZE):
            tn = TERRAIN_NAMES[w.t(x,y).terrain]
            terrain_counts[tn] = terrain_counts.get(tn,0) + 1

    _print({
        'seed':          g.world.seed,
        'turn':          g.turn,
        'map_ascii':     rows,
        'terrain_dist':  terrain_counts,
        'resource_values': {RESOURCE_NAMES[r]: round(g.world.resource_values[r], 2)
                            for r in range(NUM_RESOURCES)},
        'nations':       [{'name': n.name, 'capital': [n.capital.x, n.capital.y]
                           if n.capital else None}
                          for n in g.nations],
    }, args.pretty)


def cmd_summary(args):
    """Run simulation and emit a compact human-readable summary for sharing."""
    s = _open_session(args)
    s.run_turns(args.turns)
    g = s.game

    out   = s.snapshot()
    out['battles'] = [battle_dict(b, [n.name for n in g.nations]) for b in g.battles]

    nations  = out['nations']
    battles  = out['battles']
    events   = out['events']
    turns    = out['turn']
    seed     = out['seed']

    alive   = sorted([n for n in nations if n['alive']],     key=lambda n: -n['territory'])
    dead    = sorted([n for n in nations if not n['alive']], key=lambda n: n.get('death_turn') or 0)

    lines = []
    lines.append(f"Ancient Nations — seed {seed}, {turns} turns")
    lines.append("")

    # Standings
    lines.append("Standings:")
    for i, n in enumerate(alive, 1):
        trait = n.get('trait') or '?'
        chronicle = n.get('leader_chronicle') or (
            f"{n['leader_name']} {n.get('leader_epithet', '')}".rstrip()
            if n.get('leader_name') else ''
        )
        ruled = f", ruled by {chronicle}" if chronicle else ''
        bloc  = f", of {n['alliance']}" if n.get('alliance') else ''
        lines.append(f"  {i}. {n['name']} ({trait}) — {n['territory']} tiles, "
                     f"pop {approx_pop(n['population'])}, {n['battles_won']}W/{n['battles_lost']}L"
                     f"{bloc}{ruled}")
    for n in dead:
        dt = n.get('death_turn')
        ab = n.get('absorbed_by')
        trait = n.get('trait') or '?'
        fate = f"absorbed by {ab} at t{dt}" if ab and dt else (f"eliminated at t{dt}" if dt else "eliminated")
        lines.append(f"  ✗ {n['name']} ({trait}) — {fate}")

    # Named alliances (blocs)
    alliances = out.get('alliances') or []
    if alliances:
        lines.append("")
        lines.append("Alliances:")
        for a in alliances:
            members = ', '.join(a['members'])
            if a['dissolved_turn'] is None:
                status = f"formed t{a['formed_turn']}, active"
            elif a.get('dissolved_reason') == 'betrayal' and a.get('breaker') and a.get('victim'):
                status = (f"t{a['formed_turn']}–t{a['dissolved_turn']} "
                          f"(shattered by {a['breaker']} vs {a['victim']})")
            elif a.get('dissolved_reason') == 'absorbed' and a.get('breaker') and a.get('victim'):
                status = (f"t{a['formed_turn']}–t{a['dissolved_turn']} "
                          f"({a['breaker']} absorbed by {a['victim']})")
            elif a.get('dissolved_reason') == 'elimination' and a.get('breaker'):
                status = (f"t{a['formed_turn']}–t{a['dissolved_turn']} "
                          f"({a['breaker']} fell)")
            else:
                status = f"t{a['formed_turn']}–t{a['dissolved_turn']} (dissolved)"
            lines.append(f"  {a['name']} ({members}) — {status}")

    # Notable events — same predicate as `stream --notable`
    notable = [e for e in events if is_notable(e)]
    notable.sort(key=lambda e: e['turn'])
    if notable:
        lines.append("")
        lines.append("Notable events:")
        for e in notable[:8]:
            lines.append(f"  t{e['turn']:>4}: {e['description']}")

    # Battle totals
    lines.append("")
    lines.append(f"Battles: {out['battles_total']} total, {out['events_total']} world events")

    sys.stdout.write('\n'.join(lines) + '\n')
    sys.stdout.flush()


# ── Utilities ─────────────────────────────────────────────────────────────────

def _print(obj, pretty=False):
    if pretty:
        sys.stdout.write(json.dumps(obj, indent=2) + '\n')
    else:
        sys.stdout.write(json.dumps(obj) + '\n')
    sys.stdout.flush()


def _error(obj, pretty=False):
    """Print an error dict and exit with non-zero status."""
    _print(obj, pretty)
    sys.exit(1)


# ── Argument parsing ──────────────────────────────────────────────────────────

def build_parser():
    p = argparse.ArgumentParser(
        prog='cli.py',
        description='Ancient Nations headless CLI / API',
    )
    sub = p.add_subparsers(dest='command', required=True)

    # Shared flags
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument('--seed',    type=int, default=None,       help='World seed')
    shared.add_argument('--turns',   type=int, default=100,        help='Number of turns to simulate')
    shared.add_argument('--nations', type=int, default=NUM_NATIONS, help='Number of nations')
    shared.add_argument('--pretty',  action='store_true',          help='Pretty-print JSON')
    shared.add_argument('--no-events', action='store_true',        help='Disable random world events')

    # run
    sp = sub.add_parser('run', parents=[shared], help='Run simulation and print final state')
    sp.add_argument('--format', choices=['json', 'narrative'], default='json',
                    help='Output format (default: json)')
    sp.add_argument('--log-limit', type=int, default=50, dest='log_limit',
                    help='Max log entries in output (default 50; sim only retains up to LOG_MAX lines in memory)')

    # query
    sq = sub.add_parser('query', parents=[shared], help='Query a specific aspect of state')
    sq.add_argument('--tile',    type=str, help='Tile coordinates x,y')
    sq.add_argument('--nation',  type=str, help='Nation name (prefix match)')
    sq.add_argument('--region',  type=str, help='Outer region ox,oy')
    sq.add_argument('--events',    action='store_true', help='List all world events')
    sq.add_argument('--alliances', action='store_true', help='List all named alliances formed and dissolved')
    sq.add_argument('--from', dest='from_turn', type=int, default=None, metavar='T',
                    help='With default query or --events: only include world events with turn >= T')
    sq.add_argument('--to', dest='to_turn', type=int, default=None, metavar='U',
                    help='With default query or --events: only include world events with turn <= U')
    sq.add_argument('--format', choices=['json', 'narrative'], default='json',
                    help='narrative: prose chapter for the --from/--to window (default: json)')

    # stream
    st = sub.add_parser('stream', parents=[shared],
                        help='Emit one JSON line per turn (NDJSON)')
    st.add_argument('--notable', action='store_true',
                    help='Emit only turns with a notable event (see events.is_notable) or a nation death')
    st.add_argument('--from', dest='from_turn', type=int, default=None, metavar='T',
                    help='Only emit lines for turns >= T (full sim still runs)')
    st.add_argument('--to', dest='to_turn', type=int, default=None, metavar='U',
                    help='Only emit lines for turns <= U (full sim still runs)')

    # summary
    sub.add_parser('summary', parents=[shared],
                   help='Compact human-readable summary — standings, deaths, notable events')

    # battles
    sub.add_parser('battles', parents=[shared], help='Print full battle log')

    # map
    sm = sub.add_parser('map', parents=[shared], help='Print ASCII map and terrain info')
    sm.set_defaults(turns=0)

    return p


def main():
    # Ensure UTF-8 output even on Windows
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    parser = build_parser()
    args   = parser.parse_args()

    dispatch = {
        'run':     cmd_run,
        'query':   cmd_query,
        'stream':  cmd_stream,
        'summary': cmd_summary,
        'battles': cmd_battles,
        'map':     cmd_map,
    }
    dispatch[args.command](args)


if __name__ == '__main__':
    main()
