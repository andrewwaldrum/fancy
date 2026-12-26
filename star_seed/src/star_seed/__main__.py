"""star_seed - drones mine a fractal world; peers sync it through fancy_types.

python -m star_seed play                 three peer processes; open the page
python -m star_seed play --seed 3        another world (its own store)
python -m star_seed peer NAME --port P --peer NAME=URL ...   one peer
python -m star_seed headless --ticks 600 the peers in one process, no view
python -m star_seed replay runs/*        each stored world's final state
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from .effects import TOWER_GOAL, drones_of
from .session import (
    COLONIES,
    STRATEGY_OF,
    YOU,
    certified_digest,
    start_session,
    step_session,
)
from .store import Recipe, StoreError, replay_stores, store_of, stores_by_world
from .world import WorldSpec

FIRST_PORT = 8090
RUNS = Path("runs")
REPORT_EVERY = 100


def recipe_of(seed: int, name: str) -> Recipe:
    return Recipe(name, WorldSpec(seed), name == YOU, strategy=STRATEGY_OF[name])


def play(seed: int) -> None:
    """You and two colonies, each its own process, linked over HTTP."""
    names = [YOU, *COLONIES]
    urls = {n: f"http://127.0.0.1:{FIRST_PORT + i}" for i, n in enumerate(names)}
    children = []
    for i, name in enumerate(names):
        argv = [sys.executable, "-m", "star_seed", "peer", name]
        argv += ["--port", str(FIRST_PORT + i), "--seed", str(seed)]
        for other in names:
            if other != name:
                argv += ["--peer", f"{other}={urls[other]}"]
        children.append(subprocess.Popen(argv))
    print(f"star_seed: open {urls[YOU]}  (seed {seed}; Ctrl-C stops all three)")
    for name in names:
        print(f"  {name}: {store_of(RUNS, recipe_of(seed, name))}")
    try:
        while all(c.poll() is None for c in children):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for child in children:
            child.terminate()
        for child in children:
            child.wait()


def run_one_peer(args) -> None:
    from .process import run_peer

    others = [tuple(p.split("=", 1)) for p in args.peer]
    try:
        run_peer(recipe_of(args.seed, args.name), args.port, others, RUNS)
    except StoreError as error:
        print(f"star_seed: {error}", file=sys.stderr)
        sys.exit(1)


def report_line(session) -> str:
    state = session.peers[YOU].ledger.state
    colonies = "  ".join(
        f"{n}: {len(drones_of(state, n))} drones "
        f"tower {state['towers'].get(n, {}).get('levels', 0)}/{TOWER_GOAL}"
        for n in COLONIES
    )
    if state["winner"]:
        colonies += f"  WINNER {state['winner']}"
    ledgers = [p.ledger for p in session.peers.values()]
    point = min(certified_digest(session, n)[0] for n in session.peers)
    point = max([point, *(ledger.base_clock for ledger in ledgers)])
    digests = {ledger.digest_at_clock(point) for ledger in ledgers}
    agreed = f"agreed @{point}" if len(digests) == 1 else f"apart @{point}"
    bases = sorted({ledger.base_clock for ledger in ledgers})
    held = max(ledger.change_count() for ledger in ledgers)
    return (
        f"tick {session.peers[YOU].tick}  {colonies}  "
        f"pieces {len(state['cells'])}  certified {agreed}  "
        f"keyframe @{'/'.join(map(str, bases))} holding {held}"
    )


def run_headless(seed: int, ticks: int) -> None:
    session = start_session(WorldSpec(seed))
    for _ in range(ticks):
        step_session(session)
        if session.peers[YOU].tick % REPORT_EVERY == 0:
            print(report_line(session), flush=True)


def run_replay(stores: list[Path]) -> int:
    """Each world's final state, from the stores given (any worlds)."""
    try:
        groups = stores_by_world(stores)
        for group in groups.values():
            print_replay(*replay_stores(group))
    except StoreError as error:
        print(f"star_seed: {error}", file=sys.stderr)
        return 1
    return 0


def print_replay(world, ledger) -> None:
    state = ledger.state
    print(
        f"seed {world.spec.seed}: keyframe @{ledger.base_clock}, "
        f"{ledger.change_count()} changes after it"
    )
    print(f"pieces marked: {len(state['cells'])}  drones: {len(state['drones'])}")
    print(f"gathered: {state['gathered']}")
    print(f"final state: {ledger.digest()}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="star_seed", description=__doc__.split("\n")[0]
    )
    actions = parser.add_subparsers(dest="action", required=True)
    sub = actions.add_parser("play", help="run you and two colonies as processes")
    sub.add_argument("--seed", type=int, default=7)
    sub = actions.add_parser("peer", help="run one peer")
    sub.add_argument("name")
    sub.add_argument("--port", type=int, required=True)
    sub.add_argument("--seed", type=int, default=7)
    sub.add_argument("--peer", action="append", default=[], help="NAME=URL")
    sub = actions.add_parser("headless", help="all peers in one process, no view")
    sub.add_argument("--ticks", type=int, default=600)
    sub.add_argument("--seed", type=int, default=7)
    sub = actions.add_parser("replay", help="a stored game's final state")
    sub.add_argument("stores", nargs="+", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "play":
        play(args.seed)
    elif args.action == "peer":
        run_one_peer(args)
    elif args.action == "headless":
        run_headless(args.seed, args.ticks)
    else:
        return run_replay(args.stores)
    return 0


if __name__ == "__main__":
    sys.exit(main())
