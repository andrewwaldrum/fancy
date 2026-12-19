"""Dependent: a Value recording what something depends on, by hash; and
nested edits in Value, which it is built on."""

import unittest

from conflux import Dependent, Value
from conflux.cfdt import apply_edit, assoc_in, dissoc_in
from conflux.dependent import (
    Drift,
    content_hash,
    dependency_order,
    propagate,
    source_hash,
    stale,
)


class NestedEditTests(unittest.TestCase):
    def test_assoc_and_dissoc_copy(self):
        state = {"a": {"b": 1}}
        self.assertEqual(assoc_in(state, ["a", "c"], 2), {"a": {"b": 1, "c": 2}})
        self.assertEqual(assoc_in(state, ["x", "y"], 3)["x"], {"y": 3})
        self.assertEqual(dissoc_in(state, ["a", "b"]), {"a": {}})
        self.assertEqual(dissoc_in(state, ["nope"]), state)
        self.assertEqual(state, {"a": {"b": 1}})  # untouched
        self.assertEqual(apply_edit([1, [2]], ["set_in", [1, 0], 9]), [1, [9]])

    def test_value_nested_edits_merge(self):
        alice, bob = Value({}, replica="alice"), Value({}, replica="bob")
        alice.set_in(["deps", "x"], 1)
        bob.set_in(["deps", "y"], 2)
        alice.sync(bob)
        self.assertEqual(alice.value, {"deps": {"x": 1, "y": 2}})
        del bob["deps"]
        bob.sync(alice)
        self.assertEqual(alice.value, {})
        with self.assertRaises(ValueError):
            alice.set_in([], 1)


class DependentTests(unittest.TestCase):
    def test_pins_and_digest(self):
        f = Dependent(replica="a")
        empty = f.digest
        f.set_content(content_hash("def f(): return g()"))
        f.depend("g", "g1")
        f.depend("numpy", "1.26.4")
        self.assertEqual(f.depends, {"g": "g1", "numpy": "1.26.4"})
        before = f.digest
        self.assertNotEqual(before, empty)
        f.depend("g", "g1")  # the same pin: no edit
        self.assertEqual(len(f.changes()), 3)
        f.depend("g", "g2")
        self.assertNotEqual(f.digest, before)
        f.forget(["numpy", "missing"])
        self.assertEqual(f.depends, {"g": "g2"})

    def test_stale_and_update(self):
        f = Dependent(replica="a")
        f.depend_all({"g": "g1", "h": "h1", "lib": "1.0"})
        current = {"g": "g2", "h": "h1", "lib": None}
        self.assertEqual(
            f.stale(current), {"g": Drift("g1", "g2"), "lib": Drift("1.0", None)}
        )
        f.update(current)
        self.assertEqual(f.depends, {"g": "g2", "h": "h1"})

    def test_replicas_merge_pins(self):
        alice, bob = Dependent(replica="alice"), Dependent(replica="bob")
        alice.depend("g", "g1")
        bob.depend("numpy", "2.0")
        alice.sync(bob)
        self.assertEqual(alice.depends, bob.depends)
        self.assertEqual(alice.digest, bob.digest)

    def test_source_hash(self):
        self.assertEqual(source_hash(content_hash), source_hash(content_hash))
        self.assertNotEqual(source_hash(content_hash), source_hash(source_hash))


class PropagateTests(unittest.TestCase):
    def chain(self):
        """lib <- g <- f <- main, pinned as they are now."""
        nodes = {n: Dependent(replica="a") for n in ("g", "f", "main")}
        for name, node in nodes.items():
            node.set_content(content_hash(name))
        nodes["g"].depend("lib", "1.0")
        nodes["f"].depend("g", nodes["g"].digest)
        nodes["main"].depend("f", nodes["f"].digest)
        return nodes

    def test_a_change_reaches_everything_that_uses_it(self):
        nodes = self.chain()
        self.assertEqual(stale(nodes, {"lib": "1.0"}), {})
        before = {n: d.digest for n, d in nodes.items()}
        changed = propagate(nodes, {"lib": "2.0"})
        self.assertEqual(list(changed), ["g", "f", "main"])
        self.assertEqual(changed["g"], {"lib": Drift("1.0", "2.0")})
        self.assertTrue(all(nodes[n].digest != before[n] for n in nodes))
        self.assertEqual(stale(nodes, {"lib": "2.0"}), {})
        self.assertEqual(propagate(nodes, {"lib": "2.0"}), {})

    def test_editing_a_function_marks_its_users(self):
        nodes = self.chain()
        nodes["g"].set_content(content_hash("g, rewritten"))
        self.assertEqual(list(stale(nodes, {"lib": "1.0"})), ["f"])
        propagate(nodes)
        self.assertEqual(nodes["main"].depends["f"], nodes["f"].digest)

    def test_order_and_cycles(self):
        nodes = self.chain()
        self.assertEqual(dependency_order(nodes), ["g", "f", "main"])
        nodes["g"].depend("main", "x")
        with self.assertRaisesRegex(ValueError, "cycle: f -> g -> main -> f"):
            dependency_order(nodes)
