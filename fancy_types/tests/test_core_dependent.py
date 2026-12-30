"""The core's dependent graph against the Python it replaced: the same
components, component hashes and plans on random graphs."""

from __future__ import annotations

import random
import time
import unittest
import pytest
from collections.abc import Mapping

from fancy_types import dependent
from fancy_types.dependent import Name, Node, Pins, NodeSpec
from fancy_types.hashing import Hash, json_hash

# region: the Python it replaced


def hash_of_node(content, depends):
    pins = sorted(pin for pin in depends.values() if pin is not None)
    return json_hash({"content": content, "depends": pins})


def ref_uses(nodes: Mapping[Name, Node], name: Name) -> list[Name]:
    """The names `name` pins that are themselves in `nodes`."""
    return sorted(n for n in nodes[name].depends if n in nodes)


def ref_components(nodes: Mapping[Name, Node]) -> list[list[Name]]:
    """The nodes grouped into strongly connected components (a cycle, or
    one node), each after the components it uses (Tarjan's algorithm,
    without recursion, so deep chains are fine)."""
    index: dict[Name, int] = {}
    low: dict[Name, int] = {}
    stack: list[Name] = []
    on_stack: set[Name] = set()
    found: list[list[Name]] = []

    for root in sorted(nodes):
        if root in index:
            continue
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(ref_uses(nodes, root)))]
        while work:
            name, pending = work[-1]
            used = next(pending, None)
            if used is not None:
                if used not in index:
                    index[used] = low[used] = len(index)
                    stack.append(used)
                    on_stack.add(used)
                    work.append((used, iter(ref_uses(nodes, used))))
                elif used in on_stack:
                    low[name] = min(low[name], index[used])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[name])
            if low[name] == index[name]:
                members = []
                while not members or members[-1] != name:
                    members.append(stack.pop())
                    on_stack.discard(members[-1])
                found.append(sorted(members))
    return found


def ref_cyclic(nodes: Mapping[Name, Node], members: list[Name]) -> bool:
    """Whether a component is a cycle: more than one member, or one that
    pins itself."""
    return len(members) > 1 or members[0] in nodes[members[0]].depends


def ref_dependency_order(nodes: Mapping[Name, Node]) -> list[Name]:
    """The names, each after the ones it uses (cycles kept together)."""
    return [name for members in ref_components(nodes) for name in members]


def ref_component_hash(
    nodes: Mapping[Name, Node], members: list[Name], current: Pins
) -> Hash:
    """One hash for a cycle: every member's content and outside pins."""
    inside = set(members)

    def outside(name: Name) -> dict[Name, Hash | None]:
        pinned = nodes[name].depends.items()
        return {n: current.get(n, pin) for n, pin in pinned if n not in inside}

    return json_hash(
        sorted(hash_of_node(nodes[name].content, outside(name)) for name in members)
    )


def ref_plan(nodes: Mapping[Name, Node], external: Pins = {}) -> dict[Name, NodeSpec]:
    """What every node should be. Its content stays; each pin on another
    node is set to that node's planned hash (or, inside a cycle, the
    cycle's component hash); each pin on an `external` name is set to that
    version, or dropped if it's None. Pins on names in neither are kept as
    they are. Nothing is written."""
    current: dict[Name, Hash | None] = dict(external)
    planned: dict[Name, NodeSpec] = {}
    for members in ref_components(nodes):
        shared = ref_component_hash(nodes, members, current)
        inside = dict.fromkeys(members, shared) if ref_cyclic(nodes, members) else {}
        for name in members:
            pins = {
                n: inside.get(n, current.get(n, pin))
                for n, pin in nodes[name].depends.items()
            }
            kept = {n: pin for n, pin in pins.items() if pin is not None}
            planned[name] = NodeSpec(nodes[name].content, kept)
        current.update({name: planned[name].hash for name in members})
    return planned


# endregion


def random_graph(rng: random.Random, size: int) -> dict[Name, NodeSpec]:
    names = [f"n{i}" for i in range(size)]
    graph = {}
    for name in names:
        pins = {
            used: rng.choice(["x", "y", json_hash(used)])
            for used in rng.sample(names + ["lib", "gone"], rng.randint(0, 3))
        }
        graph[name] = NodeSpec(rng.choice([None, "c1", "c2"]), pins)
    return graph


class GraphParityTests(unittest.TestCase):
    def test_random_graphs_match(self):
        rng = random.Random(8)
        for _ in range(500):
            graph = random_graph(rng, rng.randint(1, 9))
            external = rng.choice([{}, {"lib": "2.0"}, {"lib": "2.0", "gone": None}])
            self.assertEqual(dependent.find_components(graph), ref_components(graph))
            self.assertEqual(
                dependent.dependency_order(graph), ref_dependency_order(graph)
            )
            got, expected = dependent.plan_updates(graph, external), ref_plan(
                graph, external
            )
            self.assertEqual(list(got), list(expected))
            self.assertEqual(got, expected)
            for members in ref_components(graph):
                self.assertEqual(
                    dependent.component_hash(graph, members, external),
                    ref_component_hash(graph, members, external),
                )
            for name, spec in graph.items():
                self.assertEqual(spec.hash, hash_of_node(spec.content, spec.depends))

    def test_hash_of_skips_gone_pins(self):
        self.assertEqual(
            dependent.hash_of_node("c", {"a": "1", "b": None}),
            hash_of_node("c", {"a": "1"}),
        )

    def test_empty(self):
        self.assertEqual(dependent.find_components({}), [])
        self.assertEqual(dependent.plan_updates({}), {})

    def test_malformed_nodes_raise(self):
        with self.assertRaises(TypeError):
            dependent.plan_updates({"a": NodeSpec("c", {"b": 1})})


@pytest.mark.performance
class GraphPerformanceTests(unittest.TestCase):
    def test_a_big_graph(self):
        rng = random.Random(9)
        graph = random_graph(rng, 20_000)
        started = time.perf_counter()
        dependent.plan_updates(graph, {"lib": "2.0"})
        core = time.perf_counter() - started
        started = time.perf_counter()
        ref_plan(graph, {"lib": "2.0"})
        python = time.perf_counter() - started
        print(
            f"\nplan of 20k nodes: core {core * 1e3:.0f} ms, Python {python * 1e3:.0f} ms"
        )
        self.assertLess(core, python)


if __name__ == "__main__":
    unittest.main()
