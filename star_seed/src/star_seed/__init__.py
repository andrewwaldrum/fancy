"""star_seed: worker drones mine a fractal 3D world and build towers on
power. The game's state is shared between peer processes as a
fancy_types Versioned log of effects.

    config     the game's numbers (game_config.json, and a custom file's),
               read once at startup
    noise      integer hashing and value noise, the same on every machine
    honeycomb  the tetrahedral-octahedral honeycomb in level slabs (octahedra on
               whole heights are two pyramids), and its fractal split
    world      terraced, eroded terrain, caves, crystal, bloom and spires from
               a seed
    fractal    marks on cells ("split", "gone"): breaking, surfaces, and
               what's been carved out (the changes from the seed)
    motion     bodies between the cells: workers walk, fall and climb a
               slab; ships fly
    native     the hot geometry in Rust (native/), if it's built; the same
               answers as fractal's and motion's Python
    economy    goods, parts, buildings and power: the data and arithmetic
    effects    the log's entries, and the rules (pulses, buildings, lines,
               power, workers, towers, the goal)
    codec      each effect kind as an opcode: compact payloads, one line a change
    ledger     a Versioned of effects, read incrementally, with rollback
    store      a peer's store, named by its recipe's hash: keyframe and changes
    plans      strategies (build orders), where a colony stands, and what
               its tower does next
    paths      where a worker means to walk and dig: A* over unit cubes
    bots       what a colony's workers do: jobs (build, wire, carry power,
               fit), gathering, charging
    peer       one headless game instance: a replica, its workers, inputs
    net        cursor sync between replicas, certified digests, and the
               keyframes every peer agrees to forget history at
    session    the peers in one process (headless runs, tests)
    process    one peer as a process: its loops and its HTTP server
    render     frames for the webview: incremental surfaces and carving,
               entities
    controls   a player's input, as the effects their ship writes
"""
