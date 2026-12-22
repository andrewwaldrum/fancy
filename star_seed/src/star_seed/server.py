"""The webview's server: the game runs here, headless; the page only draws.

    GET  /         the page (web/index.html)
    GET  /frames   a stream of frames (server-sent events), one per tick
    POST /input    {"steer": [dx, dy]}, {"blast": [x, y]}, {"partition": true}

One thread ticks the session TICKS_PER_SECOND times a second and renders
a frame; every open page gets each frame. Only the standard library.
"""

from __future__ import annotations

import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .render import frame_of_session
from .session import (
    TICKS_PER_SECOND,
    Session,
    blast_at,
    start_session,
    steer_your_ship,
    step_session,
    toggle_partition,
)

PAGE = Path(__file__).parent / "web" / "index.html"


class Game:
    """A session, the lock around it, and its latest frame."""

    def __init__(self, session: Session):
        self.session = session
        self.lock = threading.Lock()
        self.new_frame = threading.Condition(self.lock)
        self.frame = json.dumps(frame_of_session(session))

    def run_forever(self) -> None:
        period = 1 / TICKS_PER_SECOND
        next_tick = time.monotonic()
        while True:
            with self.lock:
                step_session(self.session)
                self.frame = json.dumps(frame_of_session(self.session))
                self.new_frame.notify_all()
            next_tick += period
            time.sleep(max(0.0, next_tick - time.monotonic()))

    def wait_for_frame(self, after: str | None) -> str:
        with self.new_frame:
            self.new_frame.wait_for(lambda: self.frame is not after, timeout=1)
            return self.frame

    def take_input(self, message: dict) -> None:
        with self.lock:
            if "steer" in message:
                dx, dy = message["steer"]
                steer_your_ship(self.session, int(dx), int(dy))
            if "blast" in message:
                x, y = message["blast"]
                blast_at(self.session, (int(x), int(y)))
            if message.get("partition"):
                toggle_partition(self.session)


def handler_for(game: Game) -> type[BaseHTTPRequestHandler]:
    # TODO is this good?  seems like you have to evaluate the class every time you call the handler.
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # quiet
            pass

        def do_GET(self) -> None:
            if self.path == "/":
                self.send_page()
            elif self.path == "/frames":
                self.stream_frames()
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if self.path != "/input":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length", 0))
            try:
                game.take_input(json.loads(self.rfile.read(length) or b"{}"))
            except (ValueError, TypeError, KeyError):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            self.send_response(HTTPStatus.NO_CONTENT)
            self.end_headers()

        def send_page(self) -> None:
            body = PAGE.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def stream_frames(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            frame = None
            try:
                while True:
                    frame = game.wait_for_frame(frame)
                    self.wfile.write(f"data: {frame}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


def serve_game(seed: int, port: int) -> None:
    """Runs the game and serves the page until interrupted."""
    game = Game(start_session(seed))
    threading.Thread(target=game.run_forever, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(game))
    server.daemon_threads = True
    print(f"star_seed: http://127.0.0.1:{port}  (seed {seed}; Ctrl-C stops)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
