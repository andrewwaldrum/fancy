# star_seed

Bots live in a procedural, destructible world. They mine ore and build
more bots. You fly a ship and blast the rock. The game state is shared
between peers as a conflux `Versioned` log, and the browser draws it in
80s neon vectors.

```sh
scripts/star_seed serve            # then open http://127.0.0.1:8090
scripts/star_seed headless --ticks 600
pytest tests                       # (conftest finds conflux beside it)
```

Controls: **WASD/arrows** fly, **space** blasts under the ship, **click**
blasts there (within the dashed ring), **P** cuts your link to the bots
and restores it.

## How it's built

```
  browser (web/index.html)          canvas, vectors, glow; draws frames,
        ^  frames (SSE)  | input    sends keys and clicks
        |                v (POST)
  server.py   one game loop, 10 ticks a second
        |
  session.py  three headless peers, and the "network" between them
   ┌──────────────┬──────────────┬──────────────┐
   you            bot-1          bot-2          each a Peer: its own
   ship inputs    its bots       its bots       Ledger (replica), and
   Ledger ◄─sync─► Ledger ◄─sync─► Ledger        what it's authority for
```

- **Only inputs and effects are logged.** The terrain is generated from
  the seed (`world.py`) on every peer and never sent. The log holds
  control inputs (`fly`, `blast`), bot effects (`spawn`, `move`, `mine`,
  `build`), and the world's own (`grow`: ore crystallizes in rock). The
  state is what replaying them makes: tile overrides, bots, ships.
- **Effects say what was tried, not the result.** `["mine", "bot-1.3", 12,
  7]` doesn't say "+1 ore". The rules (`effects.py`) decide when it
  replays, and an effect that isn't legal any more does nothing. Two bots
  mining one tile at once agree, on every peer, about who got it.
- **Each peer is the authority for its own things.** A bot's brain
  (`bots.py`) runs only on its owner, so no other peer needs to run it,
  nor its memory (its heading).
- **Sync is conflux's.** Each peer's log is a plain `Versioned` (not a
  `Value`: the edits are game effects, and the apply function is the
  rules). `Versioned.sync` exchanges the changes each side lacks.
- **A Ledger reads the log incrementally** (`ledger.py`). It wraps the
  `Versioned` and doesn't subclass it. `Versioned.value` replays from the
  start; the Ledger keeps the state it last read and applies only new
  changes. A change from another peer that sorts before what's already
  applied makes it roll back to the last checkpoint and replay from there.
  The tests check that `ledger.state == ledger.log.value`.
- **The views prove the sync.** Each pane is rendered from that peer's own
  replica, with its state hash. They match (✓) after each sync. Press P and
  they drift apart, then converge when the link is back.

Nothing in conflux changed: the game composes `Versioned` and `Change`
and supplies its own `apply`.

## Next steps

- **Separate processes:** a peer per process, syncing changes over HTTP
  (offer hashes, send what's missing). `Session.sync_peers` is the one
  place that would change.
- **Compaction:** fold old changes into a checkpoint state, so the log
  doesn't grow forever.
- **Frames as diffs:** send only the tiles that changed since the last
  frame, not every row.
