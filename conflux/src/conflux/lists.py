"""One value or many, as a list."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePath
from typing import TypeVar

T = TypeVar("T")

SINGLE = (str, bytes, PurePath)
"""Iterable, but meant as one value."""


def as_list(items: T | Iterable[T] | None) -> list[T]:
    """A single value as a list of one, any other iterable as a list, and
    None as an empty list. Strings and paths are single values."""
    if items is None:
        return []
    if isinstance(items, SINGLE) or not isinstance(items, Iterable):
        return [items]  # type: ignore[list-item]
    return list(items)
