"""Shared helpers for the fancy_types tests."""

import itertools
import json

from fancy_types import Value, Versioned


def replicas(initial, *names):
    """One Value per replica name, all from the same initial value."""
    return [Value(initial, replica=name) for name in names]


def pull(dst, src):
    """Give `dst` the changes it's missing from `src`."""
    dst.merge_changes(src.get_changes(dst.missing_hashes(src.hashes())))


def sync(a, b):
    pull(a, b)
    pull(b, a)


def sync_all(values):
    for a, b in itertools.combinations(values, 2):
        sync(a, b)
    for a, b in itertools.combinations(values, 2):
        sync(a, b)


def merge_dict(initial=None):
    """A Versioned dict whose edits are dicts merged in (the original demo)."""
    return Versioned(
        {"color": "gray", "size": 1} if initial is None else initial,
        encode=lambda edit: json.dumps(edit, sort_keys=True).encode(),
        decode=json.loads,
        apply=lambda state, edit: {**state, **edit},
    )
