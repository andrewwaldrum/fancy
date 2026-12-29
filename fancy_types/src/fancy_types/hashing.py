"""Hashing: content and structured content, named by their hash under the
Rust core's recipes (docs/recipes.md).

    object_id(kind, content)    content: bytes (text as UTF-8)    fb1:…
    json_hash(value, kind)      structured content: a JSON value  fj1:…

A hash is written `<recipe>:<64 hex digits>`. Its kind (blob, commit,
change, …) is hashed with it, so equal content of two kinds has two hashes.
Equal JSON values have equal hashes however they were written.
"""

from __future__ import annotations

from typing import Any

from fancy_types import _core

Hash = str
"""A hash, written `<recipe>:<64 hex>`."""


def object_id(kind: str, content: bytes | str) -> Hash:
    """The hash of some content, as its kind (text is hashed as UTF-8).

    Raises:
        ValueError: If the kind is empty or holds a NUL.
    """
    data = content.encode() if isinstance(content, str) else content
    return _core.hash_bytes(kind, data)


def json_hash(value: Any, kind: str = "value") -> Hash:
    """The hash of a JSON value, as its kind: equal values, equal hashes.

    Raises:
        ValueError: For NaN, the infinities, integers outside i64/u64, or
            nesting past 127.
        TypeError: For non-string dict keys, or what isn't JSON.
    """
    return _core.hash_value(kind, value)


def is_hash(text: str) -> bool:
    """Whether text is a hash: a known recipe and 64 hex digits."""
    try:
        _core.recipe_of(text)
    except ValueError:
        return False
    return True


def short_of(hash: Hash, length: int = 12) -> str:
    """The first hex digits of a hash, for showing to people; other text
    is cut to `length` as it is. Not a hash: something else may share
    them."""
    return (hash.partition(":")[2] if is_hash(hash) else hash)[:length]
