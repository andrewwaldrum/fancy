"""star_seed - bots that mine a procedural world, synced through conflux.

python -m star_seed serve              the game, and its webview
python -m star_seed serve --port 8090 --seed 3
python -m star_seed headless --ticks 600
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .effects import bots_of
from .server import serve_game
from .session import BOT_PEERS, YOU, Session, start_session, step_session

REPORT_EVERY = 100


def report_line(session: Session) -> str:
    """One line on where the game is, from your replica."""
    state = session.peers[YOU].ledger.state
    colonies = "  ".join(
        f"{n}: {len(bots_of(state, n))} bots {state['mined'].get(n, 0)} ore"
        for n in BOT_PEERS
    )
    converged = "converged" if len(set(session.digests.values())) == 1 else "apart"
    changes = session.peers[YOU].ledger.change_count()
    return f"tick {session.tick}  {colonies}  changes {changes}  {converged}"


def run_headless(seed: int, ticks: int) -> None:
    session = start_session(seed)
    for _ in range(ticks):
        step_session(session)
        if session.tick % REPORT_EVERY == 0:
            print(report_line(session), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="star_seed", description=__doc__.split("\n")[0]
    )
    actions = parser.add_subparsers(dest="action", required=True)
    serve = actions.add_parser("serve", help="run the game and serve its webview")
    serve.add_argument("--port", type=int, default=8090)
    serve.add_argument("--seed", type=int, default=7)
    headless = actions.add_parser("headless", help="run the game without a view")
    headless.add_argument("--ticks", type=int, default=600)
    headless.add_argument("--seed", type=int, default=7)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "serve":
        serve_game(args.seed, args.port)
    else:
        run_headless(args.seed, args.ticks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
