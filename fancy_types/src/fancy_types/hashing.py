"""Hashing: the one byte encoding of a JSON value, and the digests taken of
content, under the Rust core's recipes (docs/recipes.md).

A digest is written `<recipe>:<64 hex digits>`: `fj1:…` for a JSON value,
`fb1:…` for bytes. Its kind (blob, commit, change, …) is hashed with it,
so equal bytes of two kinds have two digests.
"""

from __future__ import annotations

from typing import Any

from fancy_types import _core

Hash = str
"""A digest, written `<recipe>:<64 hex>`."""

HEX_LENGTH = 64


def canonical(value: Any) -> bytes:
    """The one byte encoding of a JSON value that digests are taken of.

    Raises:
        ValueError: For NaN, the infinities, integers outside i64/u64, lone
            surrogates, or nesting past 127.
        TypeError: For non-string dict keys, or what isn't JSON.
    """
    return _core.canonical_json(value)


def content_hash(content: str | bytes) -> Hash:
    """The digest of some content, as a blob (text is encoded as UTF-8)."""
    data = content.encode() if isinstance(content, str) else content
    return _core.hash_bytes("blob", data)


def json_hash(value: Any) -> Hash:
    """The digest of a JSON value: equal values, equal digests."""
    return _core.hash_value("value", value)


def object_id(kind: str, body: bytes) -> Hash:
    """The id of an object: the digest of its body, as its kind."""
    return _core.hash_bytes(kind, body)


def recipe_of(digest: Hash) -> str:
    """The recipe a digest was taken under ("fj1", "fb1").

    Raises:
        ValueError: If it isn't a digest.
    """
    return _core.recipe_of(digest)


def hex_of(digest: Hash) -> str:
    """A digest's 64 hex digits, without its recipe: for file names and
    prefixes, where the recipe is known from the place.

    Raises:
        ValueError: If it isn't a digest.
    """
    recipe_of(digest)
    return digest.partition(":")[2]


def short_of(digest: Hash, length: int = 12) -> str:
    """The first hex digits of a digest, for showing to people; other text
    is cut to `length` as it is. Not a digest: something else may share
    them."""
    return (hex_of(digest) if is_digest(digest) else digest)[:length]


def is_digest(text: str) -> bool:
    try:
        recipe_of(text)
    except ValueError:
        return False
    return True
