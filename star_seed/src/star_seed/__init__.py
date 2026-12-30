"""star_seed: bots mine a fractal 3D world and build towers on
power. The game's state is shared between peer processes as a
fancy_types Versioned log of effects.

    config     the game's numbers (config/game_config.json, and a custom
               file's), read once at startup
    noise      integer hashing and value noise, the same on every machine
    honeycomb  the tetrahedral-octahedral honeycomb in level slabs (octahedra on
               whole heights are two pyramids), and its fractal split
    world      a world with no edge, made a chunk at a time from a seed:
               a salt flat (or hills), mesas, mountains, spires, crystal,
               bloom, caves if asked; and where the players start
    world_gen  the world options, and a look at a world from above
    fractal    marks on cells ("split", "gone"): breaking, surfaces, and
               what's been carved out (the changes from the seed)
    motion     bodies between the cells: bots walk, fall and climb a
               slab; ships fly
    native     the hot geometry in Rust (native/), if it's built; the same
               answers as fractal's and motion's Python
    economy    goods, parts, buildings and power: the data and arithmetic
    effects    the log's entries, and the rules (pulses, buildings, lines,
               power, bots, towers, the goal)
    codec      each effect kind as an opcode: compact payloads, one line a change
    ledger     a Versioned of effects, read incrementally, with rollback
    store      a peer's store, named by its recipe's hash: keyframe and changes
    plans      strategies (build orders), where a colony stands, and what
               its tower does next
    paths      where a bot means to walk and dig: A* over unit cubes
    bots       what a colony's bots do: jobs (build, wire, carry power,
               fit), gathering, charging
    players    who's in a game: you, then player-1 to player-(N-1)
    peer       one headless game instance: a replica, its bots, inputs
    net        cursor sync between replicas, certified hashes, and the
               keyframes every peer agrees to forget history at
    session    the peers in one process (headless runs, tests)
    process    one peer as a process: its loops and its HTTP server
    render     frames for the webview: the chunks loaded round what there is
               (incremental surfaces and carving), the far land's coarse
               look, entities
    controls   a player's input, as the effects their ship writes
"""
