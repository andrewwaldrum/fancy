# star_seed

Bot bots live in a procedural 3D world made of tetrahedra,
octahedra and pyramids, on level terraces. Each colony starts with a tower and one bot. The bots
mine crystal underground and pick bloom, which grows only in the land's
top layer, and carry both home to the tower's bank. Everything runs on
power: bots, buildings and towers each hold a finite amount, and
every move, strike or building spends it. The tower makes a bot at
most every 25 seconds, out of crystal, bloom and its own power. Bots
build factories, which turn crystal and bloom into tower segments, solar
cells and bot add-ons (batteries and drills). They also build solar
panels, which generate power. Power moves along power lines, or bots
carry it from one place to another. Each tower level takes segments,
crystal and power. Each colony plays a strategy, a build order, and the
first tower to 12 levels wins. You fly a ship, blast the land for
shards, and dock at your tower. The other colonies belong to automated
**players** (`player-1` … `player-N`, two by default, `plans.players` in
the config); every colony's workers are its **bots**. You and each
player are your own process; the replicas sync over HTTP as a
fancy_types `Versioned` log, and the browser draws each one in synthwave
neon: dark faces, glowing edges and a striped sun, fixed in
the sky over a far ridge: warm toward it, starry and cool away from it.

```sh
scripts/star_seed play                 # you and each player a process; open http://127.0.0.1:8090
scripts/star_seed play --seed 3        # another world
scripts/star_seed headless --ticks 600 # the same peers in one process, no view
scripts/star_seed replay runs/*        # each stored world's final state
scripts/star_seed play --config mine.json  # your own numbers (any action)
scripts/build_native                   # the hot geometry in Rust (optional: needs cargo)
pytest tests                           # (conftest finds fancy_types beside it)
```

The game's numbers are in [`game_config.json`](src/star_seed/game_config.json):
the world's shape, how pieces break, bodies' sizes, the economy, the
rules' reaches, the bots' brains and paths, the strategies, your
ship's controls and the timings. `--config FILE` merges a file onto it
that need only hold what it changes, say `{"paths": {"plan_budget":
400}}`; a key the defaults don't have is an error, so a typo can't
change nothing silently. The world, breaking, motion, economy and rules
sections are **shared**: every peer must use the same, so their digest
is part of each peer's recipe, and a game under other shared numbers
keeps its own store (and `replay` needs the same `--config`). The rest
are each peer's own. `play` hands its config to its peers. Say
`{"plans": {"players": 4}}` for four players, on ports `first_port` to
`first_port + 4`. `play` checks those ports first and starts nothing if
one is taken (most often by a `play` still running): stop that one, or
set `runtime.first_port`.

The page has **one view**, of one replica at a time, and a **map**. The
tabs at its foot (or **Tab**, **F1–F3**) pick whose replica it shows:
yours, or a colony's. They're the same game, so the camera stays put;
each tab shows whether that replica agrees (✓) at its last certified
point. **M** shows or hides the map.

You start as an **observer**: a free camera with no fog, so the whole
world shows, and status tags show from far off. **Drag** to look (or
the **arrow keys**); **WASD** flies along where you look, **Space** and
**Shift** go straight up and down, and the **wheel** flies forward and
back. The mouse is never captured while you observe. **Click** a bot,
ship, building or tower to **follow** it: the camera circles it, **drag**
circles round, the **wheel** goes nearer or further, and **WASD** or
**Esc** goes back to observing from there. **N** follows the shown
colony's next bot. The cutaway opens the ground a little ahead of
you, or round what you follow.

The **map** is the shown replica from above: the land by height and
material, everything carved out of it (bright), towers, buildings,
lines, bots and ships, and your camera's view. **Click** something on
it to follow it, or the land to look at it from there; **drag** to fly
over.

**V** switches to the **player** (in your replica), flying your ship from
a chase camera. **Click** to steer: only then is the mouse captured, and
**Esc** lets it go. The mouse steers and looks up and down; click again to
blast at the crosshair. **W/S** fly forward and back, **A/D** strafe,
**Space/Shift** climb and descend. **B** docks: near your tower, your
shards go into its bank and your ship charges from its power. **V** again
goes back to observing, from where the chase camera was. **P** cuts your
link to the other peers and restores it.

View: **T** status tags (each bot's task, add-ons, power and cargo;
each building's power and what its factory is making; each tower's
height, power, bank of goods, strategy and step, and what its next
level needs), **X** underground: carved, cutaway or off. **G** the
graphics panel, **1–7** cycle its options: shape (smooth, soft, faceted),
edges (outline, all, none), bloom, fog, scanlines, resolution, and
**cosmic liminal** (off by default): the old neon grid sea, now level
with the plain and drawn only past the world's edge, so the plain
carries on as grid to the horizon. They're kept in the browser's local
storage.

Underground, **carved** (the default) shows what's been taken out of
the world, glowing through the ground: every tunnel, stair and pit the
bots dug, pale; mined crystal magenta; picked bloom gold; blast
craters. Only changes from the seed show, never natural caves, so you
see the colonies' work, not the whole underground. The **cutaway** opens
the ground around what each pane follows: everything between the camera
and it, and above it, is cut, with a glowing rim and hatched
cross-sections where solid is cut through. Either way, bots and ships
the ground hides show as glowing ghosts.

## How it's built

```
  browser (web/index.html)   WebGL2: one view, a map; meshing in a bot
     ^ frames (SSE)      | input (POST)        every peer streams; the
     |                   v                     shown replica is drawn
  ┌────────────────┐  ┌────────────────┐  ┌────────────────┐
  │ peer you :8090 │  │ peer player-1  │  │ peer player-2  │  … to player-N
  │ ship inputs    │  │ its bots       │  │ its bots       │  process.py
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
- **In level slabs.** Neither shape has a level face, but an octahedron
  is two square pyramids base to base: an upright one (`P`) and an
  inverted one (`V`). At every whole-number height the octahedra centred
  there have their middle squares on that plane, and the squares tile
  it. So every octahedron on a whole-number height is halved, and space
  is slabs one unit high, of tetrahedra and pyramids. Level ground is the
  tops of inverted pyramids.
- **It is fractal.** A tetrahedron is 4 half-size tetrahedra and an
  octahedron; an octahedron is 6 octahedra and 8 tetrahedra; a pyramid is
  4 pyramids (the same way up, on the same plane), an octahedron and 4
  tetrahedra. Children sit on the 2× lattice, so every level is the same
  honeycomb, finer, and no cell at any level crosses a slab's plane.
  Striking a piece splits it, down to `MAX_LEVEL`, where it is gathered.
  A blast removes what's inside a sphere and splits what its edge cuts.
- **Generation** (`world.py`, `noise.py`), from the seed alone: fBm and
  ridged value noise for height, rounded to whole units, so the land is
  level terraces. Nothing is lower than the sea's level, so what was sea
  is a level plain. Then erosion passes over the heights: a height most
  of its neighbours are above fills in (first), and one nearly all are
  below wears down. Then worm caves, crystal clusters, patches of bloom
  in the top layer of the land (never deeper, so it's only found on the
  surface), light spires and a bedrock floor. Last, settling passes over
  the cells at the land's top: a gap walled in on all but one face fills
  in, and a piece of land touching at most one solid face falls away, so
  there are no lone spikes or pits. The noise is
  integer-hashed (splitmix64), so every machine builds the same world.
- **Bodies move between the cells, not on them** (`motion.py`). A bot
  or ship has a free position and a radius. It's free where its centre
  and ten probes at its radius are out of solid pieces at the finest
  level they're broken to, out of towers and buildings, and in the world.
  A bot is nearly a slab across (radius 0.42), so it needs a hole
  about a cube big to pass. **Bots walk:** something solid (or a tower
  or building) must be just under their feet, or they fall, straight
  down. A walking step is level, an axis at a time; a blocked axis climbs
  one slab at most, onto what blocked it. So a bot goes up and down
  by stairs, and anywhere else it digs. Ships fly and slide on all three
  axes. The rules check each step (a bot's must end held up, or go no
  higher off an edge, or fall straight down), so every peer agrees where
  things are. Positions are rounded to 1/64 of a cube, so they replay
  exactly.
- **The economy** (`economy.py`: pure data and arithmetic). Goods are
  the resources (crystal, bloom) and the parts (segment, cell, battery,
  drill). A colony's bank, at its tower, holds them, shared by the whole
  colony. Power is local: every bot, ship, tower and building holds
  its own, up to a capacity. A bot's move or strike, a ship's flight
  or blast, a building's erection and a factory's work each spend it.
- **A pulse a second** (`pulse` effect, one per colony, written by its
  peer). On each pulse the tower and solar panels generate power, each
  bot's own small cell trickles in a little (so a stranded bot can
  always crawl home), power lines even out power between the holders they
  join (by share of capacity, up to a rate), and factories work.
- **The steps to a tower** (`effects.py`). The tower `build`s a bot,
  at most every 25 pulses, from crystal, bloom and its own power. A
  bot `erect`s a building beside it, from the bank and its own power:
  a factory, or a solar panel (one cell; it needs open sky). It also
  `wire`s a power line between two of its colony's holders that are near
  each other. It `charge`s from a tower or panel beside it, and `share`s
  power with anything of its colony's. The tower `order`s parts from an
  idle factory, which takes their goods at once and its power pulse by
  pulse. It `fit`s add-ons to bots beside it (a battery doubles
  capacity; a drill doubles what each piece gathers), and `raise`s a
  level from segments, crystal and power. Anything illegal changes
  nothing. Your ship has no colony; its blasts gather both resources,
  and `dock` deposits and charges. The rules have a version
  (`RULES_VERSION`), which is part of each peer's recipe with the shared
  config's digest, so a log made under older rules, or other numbers,
  keeps its own store.
- **Strategies** (`plans.py`). A strategy is a build order in text, such
  as `bots:2 factory:1 solar:2 lines bots:3 solar:4 lines tower`.
  The step kinds are `bots:N`, `factory:N`, `solar:N`, `lines` (join
  every building to the tower), `addon:battery|drill` (fit every bot)
  and `tower` (the last). A colony works on the first step that isn't
  done: it gathers what that step lacks most, sets its factories to the
  parts the step needs, and builds or raises when the bank covers it.
  The named strategies mix and match: **grid** wires its panels to
  everything, **couriers** skips the lines and has bots carry power
  with batteries, **drills** stays small and gathers twice as fast, and
  **swarm** builds many bots early. You play grid, player-1 couriers,
  player-2 drills (`plans.strategy_of`; a player not named there plays
  `plans.default_strategy`). The strategy is part of each
  peer's recipe.
- **The bots' brains** (`bots.py`). Each pulse of decisions the colony
  hands out jobs: one builder for the step's building or line, couriers
  to carry power to a factory or tower that's short and not fed by a
  panel, or to a flat bot, and fits for add-ons in the bank. The rest
  gather. A bot that's low on power, too low to be sure of getting
  back, goes to charge at the nearest panel or at the tower (which keeps
  enough for its next bot or level), or waits there. Plain rock and
  soil come away whole, bloom splits once, crystal twice; bedrock never
  breaks. Bots leave the slab under each tower and building alone.
- **Paths** (`paths.py`). A bot plans its way with A* over unit cubes:
  walk to the cube beside, climb onto a solid step, step down, or fall,
  and dig out a cube in the way at a cost (four walks). So bots keep
  to open ground and tunnels already dug, and dig straight tunnels and
  stairs one slab up a slab across. A peer keeps each bot's path, and
  a survey of what its plans found of cubes, forgetting only cubes
  around pieces whose marks changed. It plans again when the goal moves
  or the bot can't follow. A bot that only shuffles about for 40
  turns wanders off on a heading for 30, then tries again.
- **Each peer has its own store, named by its recipe.** A `Recipe` is
  what's always true about a peer: its name, its world (seed and size),
  whether it flies a ship, the rules' version, and its strategy. Its hash is the store's path, `runs/<id>`,
  so the same peer always finds its store and no two peers share one. A
  running peer holds its store's lock, so a second copy of the same peer
  stops before touching it; the lock goes when the process does, even
  in a crash.
- **The world is its seed and the changes made to it.** The terrain is
  never stored: the seed regenerates it. All that differs is the marks,
  `"split"` or `"gone"` per cell, which is exactly what was dug, mined
  and blasted: the carved view draws it. A store is a fancy_types
  repository, git-like: every change is an object, appended to a pack as
  it arrives, and two refs name the recipe (with the seed) and the keyframe
  (the state, marks included, at the latest clock every peer agreed on).
  Compacting drops what the keyframe folds in (the changes at or before
  it, and the keyframe before), so a store is about five files and holds
  only what the rolling sync still needs, and a load reads just that and
  replays it. (Stores from before this layout aren't read: start afresh.)
  `replay runs/*` groups stores by
  world and replays each, from the newest keyframe among them, to the
  same final state hash whatever the order.
- **Changes are compact lines** (`codec.py`). The effect kinds are known,
  so each has an opcode: a letter and a type per field. Positions are
  whole sixty-fourths (they're on that grid), tasks one letter. A change
  is `<clock> <replica> <payload>`, in stores and sync batches alike:
  `8401 player-1 m player-1.5 2488 517 2538 h` is a bot heading home. About
  35 bytes a change, a third of the JSON it replaced; older JSON stores
  still load.

### Drawing it

- **Surfaces update incrementally** (`render.py`). A mark changes only
  its level-0 cell and the faces of the cells across its faces, so only
  those are recomputed (about 1 ms a tick, against 30–50 ms for whole
  chunks). Each surface cell says which of its faces are exposed, so the
  page draws only those. What's carved out of each chunk is kept and
  sent the same way (`carved` beside `chunks` in a frame): each gone
  piece that was solid in the seed, with a face where it meets anything
  not carved, so a tunnel is one hollow shape. The page draws it after
  the land with no depth writes: bright where the land hides it, faint
  where it's in plain sight.
- **The page meshes each chunk with a margin** of its neighbours' cells,
  so smooth normals, soft relaxing, and outline edges agree across chunk
  borders. Outline edges are creases (over 30°) and boundaries; finer
  pieces get quieter edges, so craters don't glitter.
- **Meshing runs in a Web Bot** (the `mesher` script, which is also the
  bot's source), off the page's thread: the page sends the shown
  replica's chunks as they change and uploads meshes as they come. A
  change remeshes a neighbour only if a changed cell is within its
  margin (about a fifth of the meshing it was, and the same meshes), a
  chunk changed twice before it's built is built once, and the chunks
  nearest the camera go first. Without a bot, the same queue runs on
  the page, 8 ms a frame at most.
- **Entities are assemblies** of plain solids (octahedra, boxes,
  cylinders, a tetrahedron) tinted by team, drawn easing toward where
  the latest frame puts them, so motion is fluid at 10 ticks a second.

### Speed

- **Where a tick's time went** (three peers in one process, seed 7,
  ticks 1000–1300): 12.3 ms a tick, nearly all of it asking which solid
  piece a point is in, for the rules' physics (every peer replays every
  move) and the bots' paths. `cell_at` is plain arithmetic now (no
  generators), each cell's lineage of mark keys is cached, the rules'
  room checks don't rebuild boxes, and the ledger copies states as JSON
  (its marks whole): 6.0 ms, the same game to the digest.
- **The hot geometry is in Rust** (`native/`, the `star_core` crate, by
  `native.py`): which piece a point is in, presence under the marks, and
  room, footing, falls, climbs and walks. It's a port of the Python,
  operation for operation (Python's `round` is round-half-even, so is
  its), and plain C functions for ctypes, so it needs no crates. Marks
  are mirrored a dict at a time; `fractal.mark_cell` tells the mirror of
  each change. 3.5 ms a tick. Without the library (or with
  `STAR_SEED_NATIVE=off`) the Python runs. `tests/test_native.py` checks
  that both answer the same on thousands of points and bodies, and that
  a whole game plays out the same, digest for digest, so peers agree
  whichever they run.

### The sync

- **Effects say what was tried, not the result** (`effects.py`). The rules
  decide when they replay, so two bots striking one piece agree, on
  every peer, about who got it.
- **Each peer is the authority for its own things.** A bot's choices
  (`bots.py`) run only on its owner's process.
- **Cursor sync** (`net.py`). `/sync?since=N&marked=C,C` returns the
  changes a peer has seen after its N-th, in arrival order. Each puller
  keeps a cursor per remote; a restarted remote has a new epoch, which
  resets it. `marked` is the keyframe clocks the puller has marked. When
  the remote has already forgotten past the cursor, it sends its
  keyframe whole, or only that keyframe's digest if the puller marked it
  too.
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

- **Gameplay:** bots that respond to your blasts; bloom that regrows.
