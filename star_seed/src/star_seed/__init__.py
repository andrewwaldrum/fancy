"""star_seed: a small multiplayer game in a destructible world, whose
state is shared between peers as a conflux Versioned log of effects.

    world      procedural terrain from a seed (never synced)
    effects    the log's entries, and the rules that apply them
    ledger     a Versioned of effects, read incrementally, with rollback
    bots       what a bot does next, decided by its owner
    peer       one headless game instance: a replica, its bots, its inputs
    session    the peers and the network between them
    render     frames for the webview, from each peer's own replica
    server     the game loop, and the page it streams frames to
"""
