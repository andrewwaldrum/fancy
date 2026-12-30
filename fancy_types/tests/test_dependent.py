"""Dependent: a Value recording what something depends on, by hash; and
nested edits in Value, which it is built on."""

import unittest

from fancy_types import Dependent, Value
from fancy_types.value import apply_edit
from fancy_types.dependent import (
    Drift,
    NodeSpec,
    find_components,
    dependency_order,
    plan_updates,
)
from fancy_types.hashing import object_id


def repin(nodes, external={}):
    """Makes every node what the plan says (as conflux does), and returns
    the pins each one changed."""
    planned = plan_updates(nodes, external)
    changed = {name: nodes[name].become(spec) for name, spec in planned.items()}
    return {name: drifts for name, drifts in changed.items() if drifts}


def off_plan(nodes, external={}):
    """The nodes the plan would change."""
    planned = plan_updates(nodes, external)
    return [name for name, spec in planned.items() if spec != nodes[name].spec()]


def hashes(nodes):
    return {name: node.hash for name, node in nodes.items()}


class NestedEditTests(unittest.TestCase):
    def test_assoc_and_dissoc_copy(self):
        state = {"a": {"b": 1}}
        set_in = lambda path, value: apply_edit(state, ["set_in", path, value])
        delete_in = lambda path: apply_edit(state, ["delete_in", path])
        self.assertEqual(set_in(["a", "c"], 2), {"a": {"b": 1, "c": 2}})
        self.assertEqual(set_in(["x", "y"], 3)["x"], {"y": 3})
        self.assertEqual(delete_in(["a", "b"]), {"a": {}})
        self.assertEqual(delete_in(["nope"]), state)
        self.assertEqual(state, {"a": {"b": 1}})  # untouched
        self.assertEqual(apply_edit([1, [2]], ["set_in", [1, 0], 9]), [1, [9]])

    def test_value_nested_edits_merge(self):
        alice, bob = Value({}, replica="alice"), Value({}, replica="bob")
        alice.set_in(["deps", "x"], 1)
        bob.set_in(["deps", "y"], 2)
        alice.sync_changes(bob)
        self.assertEqual(alice.value, {"deps": {"x": 1, "y": 2}})
        del bob["deps"]
        bob.sync_changes(alice)
        self.assertEqual(alice.value, {})
        with self.assertRaises(ValueError):
            alice.set_in([], 1)


class DependentTests(unittest.TestCase):
    def test_pins_and_hash(self):
        f = Dependent(replica="a")
        empty = f.hash
        f.set_content(object_id("blob", "def f(): return g()"))
        f.depend("g", "g1")
        f.depend("numpy", "1.26.4")
        self.assertEqual(f.depends, {"g": "g1", "numpy": "1.26.4"})
        before = f.hash
        self.assertNotEqual(before, empty)
        f.depend("g", "g1")  # the same pin: no edit
        self.assertEqual(len(f.changes()), 3)
        f.depend("g", "g2")
        self.assertNotEqual(f.hash, before)
        f.forget(["numpy", "missing"])
        self.assertEqual(f.depends, {"g": "g2"})

    def test_names_dont_count_only_versions(self):
        a, b = Dependent(replica="a"), Dependent(replica="a")
        a.depend("old.place.g", "g1")
        b.depend("new.place.g", "g1")
        self.assertEqual(a.hash, b.hash)
        b.depend("new.place.g", "g2")
        self.assertNotEqual(a.hash, b.hash)

    def test_replicas_merge_pins(self):
        alice, bob = Dependent(replica="alice"), Dependent(replica="bob")
        alice.depend("g", "g1")
        bob.depend("numpy", "2.0")
        alice.sync_changes(bob)
        self.assertEqual(alice.depends, bob.depends)
        self.assertEqual(alice.hash, bob.hash)


class PropagateTests(unittest.TestCase):
    def chain(self):
        """lib <- g <- f <- main, pinned as they are now."""
        nodes = {n: Dependent(replica="a") for n in ("g", "f", "main")}
        for name, node in nodes.items():
            node.set_content(object_id("blob", name))
        nodes["g"].depend("lib", "1.0")
        nodes["f"].depend("g", nodes["g"].hash)
        nodes["main"].depend("f", nodes["f"].hash)
        return nodes

    def test_a_change_reaches_everything_that_uses_it(self):
        nodes = self.chain()
        self.assertEqual(off_plan(nodes, {"lib": "1.0"}), [])
        before = {n: d.hash for n, d in nodes.items()}
        changed = repin(nodes, {"lib": "2.0"})
        self.assertEqual(list(changed), ["g", "f", "main"])
        self.assertEqual(changed["g"], {"lib": Drift("1.0", "2.0")})
        self.assertTrue(all(nodes[n].hash != before[n] for n in nodes))
        self.assertEqual(off_plan(nodes, {"lib": "2.0"}), [])
        self.assertEqual(repin(nodes, {"lib": "2.0"}), {})

    def test_editing_a_function_marks_its_users(self):
        nodes = self.chain()
        nodes["g"].set_content(object_id("blob", "g, rewritten"))
        self.assertEqual(off_plan(nodes, {"lib": "1.0"}), ["f", "main"])
        repin(nodes)
        self.assertEqual(nodes["main"].depends["f"], nodes["f"].hash)

    def test_order(self):
        nodes = self.chain()
        self.assertEqual(dependency_order(nodes), ["g", "f", "main"])
        self.assertEqual(find_components(nodes), [["g"], ["f"], ["main"]])

    def test_a_cycle_shares_a_component_hash(self):
        nodes = self.chain()
        nodes["g"].depend("main", "x")  # g -> main -> f -> g
        self.assertEqual(find_components(nodes), [["f", "g", "main"]])
        repin(nodes, {"lib": "1.0"})
        self.assertEqual(off_plan(nodes, {"lib": "1.0"}), [])
        shared = nodes["f"].depends["g"]
        self.assertEqual(nodes["g"].depends["main"], shared)
        self.assertEqual(nodes["main"].depends["f"], shared)
        before = hashes(nodes)
        repin(nodes, {"lib": "2.0"})  # reaches every member
        after = hashes(nodes)
        self.assertTrue(all(before[n] != after[n] for n in nodes))

    def test_outside_users_of_a_cycle_move_with_it(self):
        nodes = {n: Dependent(replica="a") for n in ("a", "b", "user")}
        nodes["a"].depend("b", "")
        nodes["b"].depend("a", "")
        nodes["user"].depend("a", "")
        repin(nodes)
        pinned = nodes["user"].depends["a"]
        self.assertEqual(pinned, nodes["a"].hash)
        nodes["b"].set_content(object_id("blob", "b changed"))
        repin(nodes)
        self.assertNotEqual(nodes["user"].depends["a"], pinned)

    def test_plan_writes_nothing(self):
        nodes = self.chain()
        count = sum(len(n.changes()) for n in nodes.values())
        planned = plan_updates(nodes, {"lib": "2.0"})
        self.assertEqual(planned["g"].depends, {"lib": "2.0"})
        self.assertEqual(sum(len(n.changes()) for n in nodes.values()), count)

    def test_become(self):
        node = Dependent(replica="a")
        node.become(NodeSpec(None, {"x": "1", "y": "2"}))
        changed = node.become(NodeSpec("c", {"y": "3", "z": "4"}))
        self.assertEqual(node.depends, {"y": "3", "z": "4"})
        self.assertEqual(
            changed,
            {"x": Drift("1", None), "y": Drift("2", "3"), "z": Drift(None, "4")},
        )
        self.assertEqual(node.hash, NodeSpec("c", {"y": "3", "z": "4"}).hash)


class SharedStateTests(unittest.TestCase):
    """The log steps its state in place: what a Dependent hands out must
    not change when it's edited later."""

    def test_a_spec_kept_doesnt_change_with_later_edits(self):
        node = Dependent(replica="a")
        node.set_content("fj1:" + "1" * 64)
        node.depend("x", "fj1:" + "2" * 64)
        spec = node.spec()
        hash = spec.hash
        node.depend("y", "fj1:" + "3" * 64)
        node.hash  # a read: steps the state
        self.assertEqual(spec.depends, {"x": "fj1:" + "2" * 64})
        self.assertEqual(spec.hash, hash)

    def test_depends_is_a_copy(self):
        node = Dependent(replica="a")
        node.depend("x", "fj1:" + "2" * 64)
        node.depends["z"] = "changed"
        self.assertEqual(set(node.depends), {"x"})
