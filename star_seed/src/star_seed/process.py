"""A peer as its own process: the game loop, sync over HTTP, and the page.

    GET  /          the page (web/index.html)
    GET  /config    this peer's name, and every view's name and URL
    GET  /frames    server-sent events: a frame per tick, with the chunks
                    of world that changed since this stream last sent them
    GET  /sync?since=N&marked=C,C   changes after a cursor, for a peer
                    that marked keyframes at clocks C (see net.py); 503
                    when this peer is isolated
    POST /input     a control message (see controls.py), or
                    {"isolate": true} to cut this peer off, or reconnect it
    POST /view      {"x": X, "z": Z}: where the page's camera is, so the
                    world loads round it too (see render.py)

A peer listens on this machine only, or with `lan` on every address, so
a phone on the same network can show it (the iOS app, ios/). Its peers
are on this machine, at 127.0.0.1; /config gives the page their URLs at
the host the page reached, so the page finds them from anywhere.

Three threads: the game loop (RUNTIME.ticks_per_second), the sync loop (pulls
from every other peer each RUNTIME.sync_seconds), and the HTTP server. They
share the game behind one lock; fetching over the network happens
outside it.
"""

from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse, urlsplit

from .net import (
    Remote,
    SyncError,
    Marked,
    batch_since,
    certified_clock,
    certified_point,
    diverged_from,
    fetch_over_http,
    keep_keyframes,
    pull_from,
)
from .peer import Peer, make_peer, queue_input, start_peer, step_peer
from .render import (
    Centre,
    Sent,
    Surfaces,
    centres_of,
    entity_frame,
    frame_json,
    refresh_view,
)
from .store import (
    Recipe,
    compact_store,
    journal_to,
    load_store,
    lock_store,
    open_store,
    store_of,
)
from .world import generate_world
from .config import RUNTIME


# region the host: where a peer listens, and where the page finds it

Host = str
LOOPBACK: Host = "127.0.0.1"
EVERY_ADDRESS: Host = "0.0.0.0"
LOOPBACK_NAMES = (LOOPBACK, "localhost", "::1")


def listen_host_of(lan: bool) -> Host:
    """Where a peer listens: on every address with `lan`, else this machine."""
    return EVERY_ADDRESS if lan else LOOPBACK


def lan_addresses() -> list[Host]:
    """This machine's IPv4 addresses a phone on its network could use: its
    name's first (its Wi-Fi or wired ones), then the default route's (which
    may be a VPN's). Not the loopback; empty if it has none. Nothing is
    sent: connecting a UDP socket only picks the route."""
    found: list[Host] = []
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # TEST-NET-1: never answered
            found.append(probe.getsockname()[0])
        except OSError:
            pass
    return [a for a in dict.fromkeys(found) if not a.startswith("127.")]


def lan_address() -> Host:
    """The address to show for this machine on its network, or the loopback."""
    return next(iter(lan_addresses()), LOOPBACK)


def url_at(url: str, host: Host) -> str:
    """The URL with a loopback host swapped for `host`; any other as it is."""
    parts = urlsplit(url)
    if parts.hostname not in LOOPBACK_NAMES:
        return url
    named = f"[{host}]" if ":" in host else host
    port = f":{parts.port}" if parts.port else ""
    return parts._replace(netloc=f"{named}{port}").geturl()


def views_seen_from(views: list[dict], host_header: str | None) -> list[dict]:
    """The views as a page sees them that reached this peer by `host_header`
    (the request's Host): the peers on this machine are at that host too."""
    host = urlsplit(f"//{host_header}").hostname if host_header else None
    if not host or host in LOOPBACK_NAMES:
        return views
    return [{**view, "url": url_at(view["url"], host)} for view in views]


def is_port_free(port: int, host: Host = LOOPBACK) -> bool:
    """Whether a peer could listen on a port at `host` now (binding it as
    the peer's server does)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def ports_in_use(ports: int | list[int], host: Host = LOOPBACK) -> list[int]:
    """The ports no peer could listen on at `host` now."""
    ports = [ports] if isinstance(ports, int) else ports
    return [port for port in ports if not is_port_free(port, host)]


# endregion


PAGE = Path(__file__).parent / "web" / "index.html"


class Isolated(Exception):
    """This peer is cut off, and doesn't answer syncs."""


class PeerGame:
    """One peer, its links to the others, and what it shows."""

    def __init__(
        self, peer: Peer, remotes: list[Remote], views: list[dict], store: Path
    ):
        self.peer = peer
        self.remotes = remotes
        self.store = store
        self.views = views
        self.epoch = uuid.uuid4().hex
        self.isolated = False
        self.lock = threading.Lock()
        self.new_frame = threading.Condition(self.lock)
        self.surfaces = Surfaces(peer.world)
        base = peer.ledger.base_clock
        self.certified: tuple[int, str] = (base, peer.ledger.hash_at_clock(base))
        self.diverged: list[int] = []
        self.stored_base = base
        """The base the store holds: compacted again when the ledger's moves."""
        self.frame_number = 0
        self.entities = "{}"
        self.view: Centre | None = None
        """Where the page's camera last was."""
        with self.lock:
            self.render()

    # --- loops ---

    def render(self) -> None:
        """A new frame (call holding the lock)."""
        state = self.peer.ledger.state
        centres = ([self.view] if self.view else []) + centres_of(state)
        refresh_view(self.surfaces, state["cells"], centres)
        frame = entity_frame(self.peer, self.certified, self.isolated, self.diverged)
        self.entities = json.dumps(frame, separators=(",", ":"))
        self.frame_number += 1
        self.new_frame.notify_all()

    def tick_forever(self) -> None:
        period, next_tick = 1 / RUNTIME.ticks_per_second, time.monotonic()
        while True:
            with self.lock:
                step_peer(self.peer)
                self.render()
            next_tick += period
            time.sleep(max(0.0, next_tick - time.monotonic()))

    def sync_forever(self) -> None:
        while True:
            time.sleep(RUNTIME.sync_seconds)
            if self.isolated:
                continue
            for remote in self.remotes:
                try:
                    pull_from(self.peer.ledger, remote, self.lock)
                except SyncError:
                    pass  # it's down or isolated: try again next time
            with self.lock:
                self.certify()
                self.keep_keyframes()

    def certify(self) -> None:
        """The hash at the latest certified point, if it moved."""
        ledger = self.peer.ledger
        clock = certified_clock(ledger, self.remotes)
        point = max(certified_point(clock), ledger.base_clock)
        if point != self.certified[0]:
            self.certified = (point, ledger.hash_at_clock(point))

    def keep_keyframes(self) -> None:
        """Marks keyframes, and forgets history the peers agree on (here,
        or as a newer base taken from a peer)."""
        ledger = self.peer.ledger
        keep_keyframes(ledger, self.remotes)
        if ledger.base_clock != self.stored_base:
            compact_store(self.store, ledger)
            self.stored_base = ledger.base_clock
        self.diverged = diverged_from(ledger, self.remotes)

    # --- requests ---

    def batch(self, cursor: int, marked: Marked = ()) -> dict:
        with self.lock:
            if self.isolated:
                raise Isolated()
            return batch_since(self.peer.ledger, self.epoch, cursor, marked)

    def take_input(self, message: dict) -> None:
        """A control message: "isolate" here, the rest at the next tick."""
        if not isinstance(message, dict):
            raise TypeError("input is a JSON object")
        with self.lock:
            if message.get("isolate"):
                self.isolated = not self.isolated
            queue_input(self.peer, message)

    def take_view(self, message: dict) -> None:
        """Where the page's camera is: {"x": X, "z": Z}."""
        x, z = float(message["x"]), float(message["z"])
        if not (abs(x) < 1e6 and abs(z) < 1e6):
            raise ValueError("a view is a place in the world")
        with self.lock:
            self.view = (x, z)

    def next_frame(self, after: int, sent: Sent) -> tuple[int, str]:
        """The next frame after number `after`, with the chunks not yet sent."""
        with self.new_frame:
            self.new_frame.wait_for(lambda: self.frame_number != after, timeout=1)
            return self.frame_number, frame_json(self.surfaces, sent, self.entities)


class PeerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, game: PeerGame):
        super().__init__(address, PeerHandler)
        self.game = game


class PeerHandler(BaseHTTPRequestHandler):
    server: PeerServer

    def log_message(self, *args) -> None:  # quiet
        pass

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/":
            self.send_body(PAGE.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/config":
            game = self.server.game
            views = views_seen_from(game.views, self.headers.get("Host"))
            config = {"name": game.peer.name, "views": views}
            self.send_json(config)
        elif url.path == "/sync":
            query = parse_qs(url.query)
            try:
                since = int(query.get("since", ["0"])[0])
                marked = tuple(
                    int(c) for c in query.get("marked", [""])[0].split(",") if c
                )
            except ValueError:
                self.send_error(
                    HTTPStatus.BAD_REQUEST, "since and marked are whole numbers"
                )
                return
            try:
                self.send_json(self.server.game.batch(since, marked))
            except Isolated:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "isolated")
        elif url.path == "/frames":
            self.stream_frames()
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        takers = {
            "/input": self.server.game.take_input,
            "/view": self.server.game.take_view,
        }
        if self.path not in takers:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            takers[self.path](json.loads(self.rfile.read(length) or b"{}"))
        except (ValueError, TypeError, KeyError, IndexError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")  # the page posts to every peer
        self.end_headers()

    def send_body(self, body: bytes, kind: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up waiting (a sync timeout)

    def send_json(self, value) -> None:
        self.send_body(json.dumps(value).encode(), "application/json")

    def stream_frames(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        number, sent = 0, Sent()
        try:
            while True:
                number, frame = self.server.game.next_frame(number, sent)
                self.wfile.write(f"data: {frame}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def catch_up(peer: Peer, remotes: list[Remote]) -> None:
    """Pulls what the others hold before writing anything: a peer new to a
    game that has forgotten its start takes their keyframe first, so its
    own first changes come after it (not before, where they'd be ignored)."""
    for remote in remotes:
        try:
            pull_from(peer.ledger, remote)
        except SyncError:
            pass  # not up yet: its changes come by the sync loop


def run_peer(
    recipe: Recipe,
    port: int,
    others: list[tuple[str, str]],
    workspace: Path,
    host: Host = LOOPBACK,
) -> None:
    """Runs one peer, listening at `host`, until interrupted. `others` are
    (name, url) pairs. Resumes from its store in `workspace`, which it holds
    while it runs.

    Raises:
        StoreError: If another process is running this peer.
    """
    name, store = recipe.name, store_of(workspace, recipe)
    open_store(store, recipe)
    held = lock_store(store)  # noqa: F841 - held until this process ends
    world = generate_world(recipe.spec)
    peer = make_peer(name, world, recipe.flies_ship, strategy=recipe.strategy)
    load_store(store, peer.ledger)  # already in the store: not journaled again
    peer.ledger.journal = journal_to(store)
    remotes = [Remote(other, fetch_over_http(url)) for other, url in others]
    loaded = peer.ledger.base_clock
    catch_up(peer, remotes)
    if peer.ledger.base_clock != loaded:
        compact_store(store, peer.ledger)
    start_peer(peer)
    views = [{"name": name, "url": f"http://{LOOPBACK}:{port}"}] + [
        {"name": other, "url": url} for other, url in others
    ]
    game = PeerGame(peer, remotes, views, store)
    for loop in (game.tick_forever, game.sync_forever):
        threading.Thread(target=loop, daemon=True).start()
    server = PeerServer((host, port), game)
    held_changes = peer.ledger.change_count()
    shown = lan_address() if host == EVERY_ADDRESS else LOOPBACK
    print(f"{name}: http://{shown}:{port}  store {store}  ({held_changes} changes)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
