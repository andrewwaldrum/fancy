"""fancy_types: conflict-free data types, values that replicas edit apart
and merge.

A versioned value is an initial state plus a log of changes. Each change
holds one encoded edit, stamped with a Lamport clock and the name of the
replica that wrote it, and is identified by its hash. Replicas exchange the
changes the other is missing. A value is its initial state with every change
applied in one deterministic order, so replicas holding the same changes
hold the same value, whatever order the changes arrived in.

Modules, from the bottom up:
    hashing     the hashes of content (object_id) and of JSON values
                (json_hash).
    change      Change: one edit, named by its hash; ordering and replay.
    versioned   Versioned: a replica's log of changes over any state.
    squash      Squash methods and Keyframe: making a history smaller.
    horizon     When history is final, and when every replica agrees to
                forget it.
    value       Value: a Versioned that edits like an int, dict, list, set.
    dependent   Dependent: a Value recording what a thing depends on.
    domains     Domain, Domains: named parts and their values (versions).
    lists       as_list: one value or many, as a list.
    at_rest     a Versioned at rest: its changes in a store, a ref to its
                head; save, load, settle, history.
    store       Store and Refs: content by hash and the names pointing
                at it; in a directory like git's, in memory, or composed.
    _core       the Rust core's binding, the reference under all of them:
                recipes (docs/recipes.md), the logs (Log, ValueLog),
                required, horizon, dependent graphs, domain rules.

The tools built on them (cit, pedigree) are the conflux project.

Example:
    >>> alice = Value(1, replica="alice")
    >>> bob = Value(1, replica="bob")
    >>> alice += 1
    >>> bob += 1
    >>> alice.sync_changes(bob)
    >>> alice.value, bob.value
    (3, 3)
"""

__version__ = "0.1.0"

from fancy_types.change import Change
from fancy_types.dependent import Dependent
from fancy_types.domains import Domain, Domains
from fancy_types.squash import Keyframe, combine_with, drop_redundant
from fancy_types.store import Repository, repository
from fancy_types.value import Value
from fancy_types.versioned import Memo, Versioned
