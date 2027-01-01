"""star_seed - bots mine a fractal world; peers sync it through fancy_types.

python -m star_seed play                 a peer process for you and each player; open the page
python -m star_seed play --seed 3        another world (its own store)
python -m star_seed play --lan           listen on the network too: for the iOS app
python -m star_seed peer NAME --port P --peer NAME=URL ...   one peer
python -m star_seed headless --ticks 600 the peers in one process, no view
python -m star_seed replay $WORKSPACE/star_seed_run_*   each stored world's final state
python -m star_seed world_gen --seed 3   a world's options, starts and map

Each takes --config FILE: settings merged onto config/game_config.json
(see config.py), and the world gen options --terrain and --caves over
that. Its shared sections (the world, the rules) must be every peer's,
so `play` gives its peers its own.
"""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from fancy_types.workspace import workspace_root

from .effects import bots_of
from .session import (
    YOU,
    certified_hash,
    peer_names,
    start_session,
    step_session,
    strategy_for,
)
from .store import Recipe, StoreError, replay_stores, store_of, stores_by_world
from .world import WorldSpec
from .world_gen import WorldGenOptions, cli_flags_of, overrides_of, world_gen_report
from .config import (
    CAVES,
    ECONOMY,
    PLANS,
    TERRAINS,
    RUNTIME,
    ConfigError,
    use_config_file,
)

def recipe_of(seed: int, name: str) -> Recipe:
    return Recipe(name, WorldSpec(seed), name == YOU, strategy=strategy_for(name))


def play(
    seed: int, config: Path | None, options: WorldGenOptions, lan: bool = False
) -> int:
    """You and the players (PLANS.players, you among them), each its own
    process, linked over HTTP; with `lan`, listening on the network too.
    Nothing starts if a port is taken."""
    from .process import LOOPBACK, lan_addresses, listen_host_of, ports_in_use

    names = peer_names()
    ports = {n: RUNTIME.first_port + i for i, n in enumerate(names)}
    urls = {n: f"http://{LOOPBACK}:{port}" for n, port in ports.items()}
    busy = ports_in_use(list(ports.values()), listen_host_of(lan))
    if busy:
        print(
            f"star_seed: port{'s' if len(busy) > 1 else ''} "
            f"{', '.join(map(str, busy))} in use "
            "(another star_seed running? stop it, or set runtime.first_port)",
            file=sys.stderr,
        )
        return 1
    children = []
    for name in names:
        argv = [sys.executable, "-m", "star_seed", "peer", name]
        argv += ["--port", str(ports[name]), "--seed", str(seed)]
        if config is not None:
            argv += ["--config", str(config.resolve())]
        argv += cli_flags_of(options) + ["--players", str(PLANS.players)]
        argv += ["--lan"] if lan else []
        for other in names:
            if other != name:
                argv += ["--peer", f"{other}={urls[other]}"]
        children.append(subprocess.Popen(argv))
    print(f"star_seed: open {urls[YOU]}  (seed {seed}; Ctrl-C stops all {len(names)})")
    if lan:
        hosts = [*lan_addresses(), socket.gethostname()]
        print(f"  on the network (the iOS app): {'  '.join(f'{h}:{ports[YOU]}' for h in hosts)}")
    for name in names:
        print(f"  {name}: {store_of(workspace_root(), recipe_of(seed, name))}")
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
    return 0


def run_one_peer(args) -> None:
    from .process import listen_host_of, ports_in_use, run_peer

    others = [tuple(p.split("=", 1)) for p in args.peer]
    host = listen_host_of(args.lan)
    if ports_in_use(args.port, host):
        print(f"star_seed: port {args.port} in use", file=sys.stderr)
        sys.exit(1)
    try:
        run_peer(recipe_of(args.seed, args.name), args.port, others, workspace_root(), host)
    except StoreError as error:
        print(f"star_seed: {error}", file=sys.stderr)
        sys.exit(1)


def report_line(session) -> str:
    state = session.peers[YOU].ledger.state
    colonies = "  ".join(
        f"{n}: {len(bots_of(state, n))} bots "
        f"tower {state['towers'].get(n, {}).get('levels', 0)}/{ECONOMY.tower_goal}"
        for n in peer_names()
    )
    if state["winner"]:
        colonies += f"  WINNER {state['winner']}"
    ledgers = [p.ledger for p in session.peers.values()]
    point = min(certified_hash(session, n)[0] for n in session.peers)
    point = max([point, *(ledger.base_clock for ledger in ledgers)])
    hashes = {ledger.hash_at_clock(point) for ledger in ledgers}
    agreed = f"agreed @{point}" if len(hashes) == 1 else f"apart @{point}"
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
        if session.peers[YOU].tick % RUNTIME.report_every == 0:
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
    print(f"pieces marked: {len(state['cells'])}  bots: {len(state['bots'])}")
    print(f"gathered: {state['gathered']}")
    print(f"final state: {ledger.hash()}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="star_seed", description=__doc__.split("\n")[0]
    )
    actions = parser.add_subparsers(dest="action", required=True)
    sub = actions.add_parser("play", help="run you and the players as processes")
    sub.add_argument("--seed", type=int, default=7)
    add_lan_argument(sub)
    add_config_argument(sub)
    sub = actions.add_parser("peer", help="run one peer")
    sub.add_argument("name")
    sub.add_argument("--port", type=int, required=True)
    sub.add_argument("--seed", type=int, default=7)
    sub.add_argument("--peer", action="append", default=[], help="NAME=URL")
    add_lan_argument(sub)
    add_config_argument(sub)
    sub = actions.add_parser("headless", help="all peers in one process, no view")
    sub.add_argument("--ticks", type=int, default=600)
    sub.add_argument("--seed", type=int, default=7)
    add_config_argument(sub)
    sub = actions.add_parser("replay", help="a stored game's final state")
    sub.add_argument("stores", nargs="+", type=Path)
    add_config_argument(sub)
    sub = actions.add_parser(
        "world_gen", help="a world's options, where each player starts, and its map"
    )
    sub.add_argument("--seed", type=int, default=7)
    sub.add_argument("--span", type=int, default=160, help="columns across the map")
    sub.add_argument("--width", type=int, default=96, help="characters across the map")
    add_config_argument(sub)
    return parser


def add_lan_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--lan",
        action="store_true",
        help="listen on the network too, so a phone can show it (the iOS app)",
    )


def add_config_argument(parser: argparse.ArgumentParser) -> None:
    """--config, and the world gen options over it."""
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="a JSON file of settings, merged onto config/game_config.json",
    )
    parser.add_argument("--terrain", choices=TERRAINS, help="world.terrain")
    parser.add_argument("--caves", choices=CAVES, help="world.caves")
    parser.add_argument("--players", type=int, help="plans.players: you and the bots")


def world_gen_options_of(args: argparse.Namespace) -> WorldGenOptions:
    return WorldGenOptions(args.terrain, args.caves)


def overrides_of_args(args: argparse.Namespace) -> dict:
    overrides = overrides_of(world_gen_options_of(args))
    if args.players is not None:
        overrides["plans"] = {"players": args.players}
    return overrides


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        use_config_file(args.config, overrides_of_args(args))
    except ConfigError as error:
        print(f"star_seed: {error}", file=sys.stderr)
        return 1
    if args.action == "play":
        return play(args.seed, args.config, world_gen_options_of(args), args.lan)
    elif args.action == "world_gen":
        print(world_gen_report(args.seed, args.span, args.width))
    elif args.action == "peer":
        run_one_peer(args)
    elif args.action == "headless":
        run_headless(args.seed, args.ticks)
    else:
        return run_replay(args.stores)
    return 0


if __name__ == "__main__":
    sys.exit(main())
