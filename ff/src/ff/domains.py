"""Domains in a repository: the declarations a revision tracks.

The types and pure functions are `fancy_types.domains`; this adds what a
repository needs. Declarations live in a tracked file, `domains.jsonl`, one
JSON object per line, so they are versioned and merged with the code.
Merging works line by line: concurrent edits to different domains both
land, and concurrent assignments to the same domain leave two equations
for it, a conflict that `configure` reports instead of silently choosing.

A folder's value is computed: the instance id of the files under it, so it
changes exactly when they do.
"""

from __future__ import annotations

from collections.abc import Iterable

from fancy_data_store.objects import Files, Id, instance_id
from fancy_types.domains import *  # noqa: F401,F403 (this module extends it)
from fancy_types.domains import JSON, Configuration, Domain, KindRule, register_kind
from fancy_types.hashing import short_of

from fancy_types import domains as core

SHORT_HASH = 12


def show_short_hash(value: JSON) -> str:
    return short_of(value, SHORT_HASH) if value else core.show_value(value)


def show_kept_apart(value: JSON) -> str:
    return "(kept apart from commits)"


register_kind(
    "folder",
    KindRule(True, False, "files under a path; value: their hash", show_short_hash),
)
register_kind(
    "submodule",
    KindRule(True, True, "a nested repository; value: its pin", show_short_hash),
)
register_kind(
    "store",
    KindRule(
        True, False, "a nested repository kept apart from commits", show_kept_apart
    ),
)
KINDS = tuple(core.KIND_RULES)
"""Every kind with rules: the core's and the vcs's."""

DOMAINS_FILE = "domains.jsonl"
"""The tracked file in the work tree that declares the domains. It's
versioned and merged with the code, so a revision's configuration is
whatever its own copy says; `.ff/` is per clone and never committed, so
it can't hold them."""


def parse_domains(text: str) -> list[Domain]:
    """Reads the declarations in a domains file.

    Raises:
        DomainError: If a line isn't a valid declaration.
    """
    return core.parse_domains(text, origin=DOMAINS_FILE)


def folder_value(path: str, files: Files) -> Id:
    """The instance id of the files under `path`, keyed relative to it."""
    if path == ".":
        return instance_id(files)
    prefix = path.rstrip("/") + "/"
    inside = {p[len(prefix) :]: b for p, b in files.items() if p.startswith(prefix)}
    return instance_id(inside)


def value_of(domain: Domain, files: Files) -> JSON:
    if domain.kind == "folder":
        return folder_value(domain.path or ".", files)
    return domain.value


def configure(domains: Iterable[Domain], files: Files) -> Configuration:
    """The equations the declarations and the files of the same revision
    (path -> blob id) give."""
    return core.configure(domains, lambda domain: value_of(domain, files))
