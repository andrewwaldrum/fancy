"""Conflict-free data types: values that replicas edit apart and merge.

A versioned value is an initial state plus a log of changes. Each change
holds one encoded edit, stamped with a Lamport clock and the name of the
replica that wrote it, and is identified by its hash. Replicas exchange the
changes the other is missing. A value is its initial state with every change
applied in one deterministic order, so replicas holding the same changes
hold the same value, whatever order the changes arrived in.

Modules, from the bottom up:
    hashing     canonical JSON and the hashes taken of content.
    change      Change: one edit, named by its hash; ordering and replay.
    versioned   Versioned: a replica's log of changes over any state.
    squash      Squash methods and Keyframe: making a history smaller.
    horizon     When history is final, and when every replica agrees to
                forget it.
    value       Value: a Versioned that edits like an int, dict, list, set.
    dependent   Dependent: a Value recording what a thing depends on.
    domains     Domain, Domains: named parts and their values (versions).
    pedigree    A tool: a hash for each function and class in some Python
                code that changes when anything it depends on changes.

Example:
    >>> alice = Value(1, replica="alice")
    >>> bob = Value(1, replica="bob")
    >>> alice += 1
    >>> bob += 1
    >>> alice.sync(bob)
    >>> alice.value, bob.value
    (3, 3)
"""

__version__ = "0.1.0"

from conflux.change import Change
from conflux.dependent import Dependent
from conflux.domains import Domain, Domains
from conflux.squash import Keyframe, combine_with, drop_redundant
from conflux.value import Value
from conflux.versioned import Versioned
