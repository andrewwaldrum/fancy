"""Dependency graphs: typed edges between named nodes.

A node is any name: an issue ("i-3f9a2c"), a requirement, or a reference
to something else ("commit:<id>", "path:src/app.py"). An edge says
`source` relates to `target` by `rel`:

    Edge("i-1", "depends", "i-2")    i-1 needs i-2 done first
    Edge("i-1", "parent", "r-7")     i-1 is part of r-7

Nothing here knows what a relation means; callers say which to follow.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

from fancy_types.lists import as_list

Node = str
Rel = str


@dataclass(frozen=True, order=True)
class Edge:
    """`source` relates to `target` by `rel`."""

    source: Node
    rel: Rel
    target: Node


Edges = tuple[Edge, ...]


def as_rels(rels: Rel | Iterable[Rel]) -> set[Rel]:
    return set(as_list(rels))


def targets(edges: Iterable[Edge], node: Node, rels: Rel | Iterable[Rel]) -> list[Node]:
    """What `node` points to by `rels`."""
    wanted = as_rels(rels)
    return [e.target for e in edges if e.source == node and e.rel in wanted]


def sources(edges: Iterable[Edge], node: Node, rels: Rel | Iterable[Rel]) -> list[Node]:
    """What points to `node` by `rels`."""
    wanted = as_rels(rels)
    return [e.source for e in edges if e.target == node and e.rel in wanted]


def walk(
    edges: Iterable[Edge], start: Node, rels: Rel | Iterable[Rel], reverse: bool = False
) -> Iterator[tuple[Node, int]]:
    """Every node reachable from `start` by `rels` (or against them, with
    `reverse`), once, depth first, with its depth (1: a neighbour)."""
    edges = tuple(edges)
    step = sources if reverse else targets
    seen, stack = {start}, [(n, 1) for n in reversed(step(edges, start, rels))]
    while stack:
        node, depth = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        yield node, depth
        stack.extend((n, depth + 1) for n in reversed(step(edges, node, rels)))


def reachable(
    edges: Iterable[Edge], start: Node, rels: Rel | Iterable[Rel], reverse: bool = False
) -> list[Node]:
    return [node for node, _ in walk(edges, start, rels, reverse)]


def path_between(
    edges: Iterable[Edge], start: Node, goal: Node, rels: Rel | Iterable[Rel]
) -> list[Node] | None:
    """A shortest path from `start` to `goal` by `rels`, or None."""
    edges = tuple(edges)
    came: dict[Node, Node | None] = {start: None}
    todo = [start]
    while todo:
        node = todo.pop(0)
        if node == goal:
            path = [node]
            while came[path[-1]] is not None:
                path.append(came[path[-1]])
            return path[::-1]
        for n in targets(edges, node, rels):
            if n not in came:
                came[n] = node
                todo.append(n)
    return None


def cycles(edges: Iterable[Edge], rels: Rel | Iterable[Rel]) -> list[list[Node]]:
    """Each cycle among edges of `rels`, once."""
    edges = tuple(e for e in edges if e.rel in as_rels(rels))
    found, seen = [], set()
    for edge in sorted(edges):
        back = path_between(edges, edge.target, edge.source, edge.rel)
        cycle = [edge.source, *back[:-1]] if back else None
        if cycle and frozenset(cycle) not in seen:
            seen.add(frozenset(cycle))
            found.append(cycle)
    return found


def waiting_on(
    edges: Iterable[Edge],
    node: Node,
    rels: Rel | Iterable[Rel],
    done: Callable[[Node], bool],
) -> list[Node]:
    """What `node` still waits for: what it reaches by `rels`, however
    indirectly, that isn't done."""
    return [n for n in reachable(edges, node, rels) if not done(n)]
