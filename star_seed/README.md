# star_seed

Drones live in a procedural 3D world made of tetrahedra and octahedra.
Each colony starts with one drone. It grows first: its drones mine
crystal underground and carry it home, and the tower builds a drone from
every 48 shards, up to 4. Then it rises: the drones gather crystal and
bloom, which grows only in the land's top layer, and every level of the
tower takes both. You fly a ship, blast the land for both, and raise
yours. The first tower to 12 levels wins. Each player is its own process; their replicas sync over HTTP as a
fancy_types `Versioned` log, and the browser draws each one in synthwave
neon: dark faces, glowing edges, a grid sea and a striped sun, fixed in
the sky over a far ridge: warm toward it, starry and cool away from it.

```sh
scripts/star_seed play                 # three peer processes; open http://127.0.0.1:8090
scripts/star_seed play --seed 3        # another world
scripts/star_seed headless --ticks 600 # the same peers in one process, no view
scripts/star_seed replay runs/*        # each stored world's final state
pytest tests                           # (conftest finds fancy_types beside it)
```

Controls: **W/S** fly, **A/D** turn, **R/F** up and down, **space** blasts
ahead, **click** blasts where you click, **B** deposits your shards at
your tower (fly near it), **P** cuts your link to the other peers and
restores it.

View: **T** status tags (each drone's task and cargo; each tower's
height, and what its next drone or level needs), **X** underground:
cutaway, x-ray or off. **Click a colony's pane** to follow its next
drone. **G** the graphics panel, **1–6** cycle its options: shape
(smooth, soft, faceted), edges (outline, all, none), bloom, fog,
scanlines, resolution. They're kept in the browser's local storage.

Underground, the **cutaway** opens the ground around what each pane
follows: everything between the camera and it, and above it, is cut,
with a glowing rim and hatched cross-sections where solid is cut through.
Drones and ships the ground hides still show as glowing ghosts.
**X-ray** draws the ground as faint edges, brightest near what the pane
follows, so every tunnel shows.

## How it's built

```
  browser (web/index.html)   WebGL2: per-chunk meshes, bloom, sky, sea
     ^ frames (SSE)      | input (POST)        one pane per peer, each
     |                   v                     from that peer's server
  ┌────────────────┐  ┌────────────────┐  ┌────────────────┐
  │ peer you :8090 │  │ peer bot-1     │  │ peer bot-2     │
  │ ship inputs    │  │ its drones     │  │ its drones     │  process.py
  │ Ledger         │◄─►  Ledger        │◄─►  Ledger        │  net.py
  │ runs/<recipe>  │  │ runs/<recipe>  │  │ runs/<recipe>  │  store.py
  └────────────────┘  └────────────────┘  └────────────────┘
        GET /sync?since=N  (each pulls from the others)
```

### The world

- **The honeycomb** (`honeycomb.py`). Space is tiled by regular
  tetrahedra and octahedra: each unit cube holds the tetrahedron on its
  four even corners, and an octahedron sits on each odd lattice point. A
  cell is `(kind, level, x, y, z)`.
- **It is fractal.** A tetrahedron is 4 half-size tetrahedra and an
  octahedron; an octahedron is 6 octahedra and 8 tetrahedra. Children
  sit on the 2× lattice, so every level is the same honeycomb, finer.
  Striking a piece splits it, down to `MAX_LEVEL`, where it is gathered.
  A blast removes what's inside a sphere and splits what its edge cuts.
- **Generation** (`world.py`, `noise.py`) is Minecraft-like, from the
  seed alone: fBm and ridged value noise for height, worm caves, crystal
  clusters, patches of bloom in the top layer of the land (never deeper,
  so it's only found on the surface), light spires, a bedrock floor and
  a sea level. The noise is
  integer-hashed (splitmix64), so every machine builds the same world.
- **Bodies move between the cells, not on them** (`motion.py`). A drone
  or ship has a free position and a radius. It's free where its centre
  and six probes at its radius are out of solid pieces at the finest
  level they're broken to, out of towers, and in the world. Steps slide
  an axis at a time, dropping a blocked axis, and step up ledges. The
  rules check each step's end, so every peer agrees where things are.
  Positions are rounded to 1/64 of a cube, so they replay exactly.
- **The goal** (`effects.py`, `bots.py`). Each team founds a tower where
  it starts. Shards of crystal and bloom are carried by drones, or by
  your ship, and deposited at the tower, into its bank. A colony grows
  first: while it has fewer than 4 drones its drones gather only
  crystal, and its tower builds a drone whenever the bank covers 48
  crystal (a `build` effect), and never rises. Once it's grown, the
  drones gather what the next level still lacks most of, and the bank
  raises a level whenever it covers the next one in both resources,
  each dearer than the last. Your ship has no colony, so your tower only
  rises. Your blasts gather both, half as well as striking piece by
  piece. Rock and bloom crumble after one split, so drones tunnel at a
  fair pace. The rules have a version (`RULES_VERSION`), which is part of
  each peer's recipe, so a log made under older rules keeps its own
  store.
- **Each peer has its own store, named by its recipe.** A `Recipe` is
  what's always true about a peer: its name, its world (seed and size),
  whether it flies a ship, and the rules' version. Its hash is the store's path, `runs/<id>`,
  so the same peer always finds its store and no two peers share one. A
  running peer holds its store's lock, so a second copy of the same peer
  stops before touching it; the lock goes when the process does, even
  in a crash.
- **A keyframe and the changes after it are stored.** A store holds
  `recipe.json`, `keyframe.json` (the state at the latest clock every
  peer agreed on), and `changes.txt` (the changes after it). The terrain
  is regenerated; the marks (`"split"`/`"gone"` per cell) come from the
  keyframe and the changes replayed. `replay runs/*` groups stores by
  world and replays each, from the newest keyframe among them, to the
  same final state hash whatever the order.
- **Changes are compact lines** (`codec.py`). The effect kinds are known,
  so each has an opcode: a letter and a type per field. Positions are
  whole sixty-fourths (they're on that grid), tasks one letter. A change
  is `<clock> <replica> <payload>`, in stores and sync batches alike:
  `8401 bot-1 m bot-1.5 2488 517 2538 h` is a drone heading home. About
  35 bytes a change, a third of the JSON it replaced; older JSON stores
  still load.

### Drawing it

- **Surfaces update incrementally** (`render.py`). A mark changes only
  its level-0 cell and the faces of the cells across its faces, so only
  those are recomputed (about 1 ms a tick, against 30–50 ms for whole
  chunks). Each surface cell says which of its faces are exposed, so the
  page draws only those.
- **The page meshes each chunk with a margin** of its neighbours' cells,
  so smooth normals, soft relaxing, and outline edges agree across chunk
  borders. Outline edges are creases (over 30°) and boundaries; finer
  pieces get quieter edges, so craters don't glitter.
- **Entities are assemblies** of plain solids (octahedra, boxes,
  cylinders, a tetrahedron) tinted by team, drawn easing toward where
  the latest frame puts them, so motion is fluid at 10 ticks a second.

### The sync

- **Effects say what was tried, not the result** (`effects.py`). The rules
  decide when they replay, so two drones striking one piece agree, on
  every peer, about who got it.
- **Each peer is the authority for its own things.** A drone's choices
  (`bots.py`) run only on its owner's process.
- **Cursor sync** (`net.py`). `/sync?since=N` returns the changes a peer
  has seen after its N-th, in arrival order. Each puller keeps a cursor
  per remote; a restarted remote has a new epoch, which resets it.
- **A Ledger reads the log incrementally** (`ledger.py`): it wraps a
  `Versioned`, keeps checkpoints, and rolls back when an earlier change
  arrives late. The tests check `ledger.state == ledger.log.value`.
- **Certified digests prove the sync.** A peer's certified clock is the
  earliest of its own and what each remote had when last fully pulled:
  no change can still arrive before it. Each pane shows its state's
  digest at the latest multiple of 40 below that, and all panes at the
  same point match (✓). Press P and yours stalls; restore it and it
  catches up.
- **Peers forget the history they all agree on** (fancy_types' `horizon.py`
  explains why it's safe). Every 400 clocks below its certified clock, a
  peer marks a keyframe: the state there and its digest. Marks ride on
  every `/sync` batch. The latest clock every peer has marked with the same
  digest is agreed: each peer holds all history up to it, so each rebases
  onto it and compacts its store, with no extra messages. A peer that is
  down or cut off holds everyone back, so nothing is forgotten without it.
  A peer that asks from before what's held (new, or restarted with no
  store) gets the keyframe in its batch. A differing digest is divergence:
  it's never agreed, and the frame reports it (`diverged`). Peers hold a
  few hundred changes instead of the whole game.

The game composes fancy_types' `Versioned`, `Change`, `Keyframe` and horizon
functions, and supplies its own `apply`.

## Next steps

- **Gameplay:** drones that respond to your blasts; bloom that regrows.
