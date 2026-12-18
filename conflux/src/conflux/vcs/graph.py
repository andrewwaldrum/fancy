"""Dependency graphs: typed edges between named nodes, and the questions
dependencies answer.

A node is any name: an issue ("i-3f9a2c"), a requirement, or a reference
to something else ("commit:<id>", "branch:fix", "path:src/app.py",
"domain:numpy"). An edge says `source` relates to `target` by `rel`:

    Edge("i-1", "depends", "i-2")    i-1 needs i-2 done first
    Edge("i-1", "parent", "r-7")     i-1 is part of r-7
    Edge("r-7", "ref", "path:src/")  r-7 is about src/

Nothing here knows what the relations mean; the caller says which to
follow, and which must stay acyclic. The issue tracker (tracker.py) is
built on this, but anything with dependencies can be.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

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
    return {rels} if isinstance(rels, str) else set(rels)


def targets(edges: Iterable[Edge], node: Node, rels: Rel | Iterable[Rel]) -> list[Node]:
    """What `node` points to by `rels`."""
    wanted = as_rels(rels)
    return [e.target for e in edges if e.source == node and e.rel in wanted]


def sources(edges: Iterable[Edge], node: Node, rels: Rel | Iterable[Rel]) -> list[Node]:
    """What points to `node` by `rels` (its children, or what it blocks)."""
    wanted = as_rels(rels)
    return [e.source for e in edges if e.target == node and e.rel in wanted]


def neighbours(
    reverse: bool,
) -> Callable[[Edges, Node, Rel | Iterable[Rel]], list[Node]]:
    return sources if reverse else targets


def walk(
    edges: Iterable[Edge],
    start: Node | Iterable[Node],
    rels: Rel | Iterable[Rel],
    reverse: bool = False,
) -> Iterator[tuple[Node, int]]:
    """Every node reachable from `start` by `rels` (or against them), once,
    depth first, with its depth (1 for a direct neighbour)."""
    edges, step = tuple(edges), neighbours(reverse)
    starts = [start] if isinstance(start, str) else list(start)
    seen = set(starts)
    stack = [(n, 1) for s in reversed(starts) for n in reversed(step(edges, s, rels))]
    while stack:
        node, depth = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        yield node, depth
        stack.extend((n, depth + 1) for n in reversed(step(edges, node, rels)))


def reachable(
    edges: Iterable[Edge],
    start: Node | Iterable[Node],
    rels: Rel | Iterable[Rel],
    reverse: bool = False,
) -> list[Node]:
    """`walk` without depths."""
    return [node for node, _ in walk(edges, start, rels, reverse)]


def path_between(
    edges: Iterable[Edge], start: Node, goal: Node, rels: Rel | Iterable[Rel]
) -> list[Node] | None:
    """A path from `start` to `goal` by `rels`, or None."""
    edges = tuple(edges)
    came: dict[Node, Node | None] = {start: None}
    todo = [start]
    while todo:
        node = todo.pop(0)
        if node == goal:
            path = [node]
            while came[path[-1]] is not None:
                path.append(came[path[-1]])
            return list(reversed(path))
        for n in targets(edges, node, rels):
            if n not in came:
                came[n] = node
                todo.append(n)
    return None


def cycle_if_added(edges: Iterable[Edge], edge: Edge) -> list[Node] | None:
    """The cycle adding `edge` would close (through edges of its rel), or
    None: the path back from its target to its source, plus the edge."""
    back = path_between(edges, edge.target, edge.source, edge.rel)
    return None if back is None else [edge.source, *back]


def cycles(edges: Iterable[Edge], rels: Rel | Iterable[Rel]) -> list[list[Node]]:
    """Cycles among edges of `rels`, each once (as found from its first
    node in sorted order)."""
    edges = tuple(e for e in edges if e.rel in as_rels(rels))
    found, seen = [], set()
    for edge in sorted(edges):
        back = path_between(edges, edge.target, edge.source, edge.rel)
        if back is not None:
            cycle = [edge.source, *back[:-1]]
            key = frozenset(cycle)
            if key not in seen:
                seen.add(key)
                found.append(cycle)
    return found


def order(
    nodes: Iterable[Node], edges: Iterable[Edge], rels: Rel | Iterable[Rel]
) -> list[Node]:
    """`nodes` with each after what it points to by `rels` (dependencies
    first); ties keep the given order, and cycles are broken where found."""
    edges, done, out = tuple(edges), set(), []

    def visit(node: Node, path: set[Node]) -> None:
        if node in done or node in path:
            return
        for n in targets(edges, node, rels):
            if n in wanted:
                visit(n, path | {node})
        done.add(node)
        out.append(node)

    wanted = list(nodes)
    for node in wanted:
        visit(node, set())
    return out


def waiting_on(
    edges: Iterable[Edge],
    node: Node,
    rels: Rel | Iterable[Rel],
    done: Callable[[Node], bool],
) -> list[Node]:
    """What `node` still waits for: everything it reaches by `rels`,
    however indirectly, that isn't done."""
    return [n for n in reachable(edges, node, rels) if not done(n)]


def ready(
    nodes: Iterable[Node],
    edges: Iterable[Edge],
    rels: Rel | Iterable[Rel],
    done: Callable[[Node], bool],
) -> list[Node]:
    """The nodes not done whose dependencies all are."""
    edges = tuple(edges)
    return [n for n in nodes if not done(n) and not waiting_on(edges, n, rels, done)]
