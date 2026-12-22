"""Hashing: the one byte encoding of a JSON value, and the hashes taken of
content. Every id in conflux is a hashed hex digest."""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any

Hash = str
"""A  hex digest."""


def canonical(value: Any) -> bytes:
    """The one byte encoding of a JSON value that ids are taken of."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def content_hash(content: str | bytes, hasher=sha256) -> Hash:
    """The hash of some content (text is encoded as UTF-8)."""
    data = content.encode() if isinstance(content, str) else content
    return hasher(data).hexdigest()


def json_hash(value: Any) -> Hash:
    """The hash of a JSON value: equal values, equal hashes."""
    return content_hash(canonical(value))


def object_id(kind: str, body: bytes) -> Hash:
    """The id of an object: the hash of its kind and body."""
    return content_hash(kind.encode() + b"\0" + body)
