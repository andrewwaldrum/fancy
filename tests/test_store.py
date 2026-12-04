import json
import unittest
from dataclasses import dataclass

from fancy.gen_data import generate, stats
from fancy.store import (
    Change,
    archive,
    diff,
    format_changes,
    from_objects,
    leaf_key,
    to_objects,
    to_store,
    unarchive,
)
from fancy.store import (
    Node,
    Ref,
    Store,
    to_store,
    format_json,
    show,
    store_value,
    store_to_json,
)


@dataclass
class User:
    name: str
    tags: list[str]


class ToJsonTests(unittest.TestCase):
    def test_serializes_nested_dataclasses_and_json_values(self):
        store = to_store(
            {"users": [User("Alice", ["admin"]), User("Bob", [])], "enabled": True}
        )

        self.assertEqual(
            json.loads(store_to_json(store)),
            {
                "users": [
                    {"name": "Alice", "tags": ["admin"]},
                    {"name": "Bob", "tags": []},
                ],
                "enabled": True,
            },
        )

    def test_rejects_unsupported_values(self):
        store = to_store({"value": {1, 2}})

        with self.assertRaisesRegex(TypeError, "set is not JSON serializable"):
            store_to_json(store)


@dataclass
class Address:
    city: str
    country: str


@dataclass
class Employee:
    name: str
    role: str
    address: Address
    skills: list[str]


def org_data():
    """Nested dicts several levels deep, with dataclasses, lists of dicts,
    and plenty of repeated leaves ("dev", "London", 3, True) across branches."""
    return {
        "name": "Acme",
        "founded": 1999,
        "settings": {
            "debug": True,
            "retries": 3,
            "limits": {"cpu": 4, "memory": "8Gi", "burst": {"cpu": 8, "enabled": True}},
        },
        "teams": {
            "platform": {
                "lead": Employee("Ada", "dev", Address("London", "UK"), ["go", "k8s"]),
                "size": 3,
                "tags": ["infra", "dev"],
            },
            "web": {
                "lead": Employee("Lin", "dev", Address("London", "UK"), ["ts", "go"]),
                "size": 5,
                "tags": ["frontend", "dev"],
                "oncall": [{"who": "Lin", "days": 3}, {"who": "Sam", "days": 4}],
            },
        },
        "offices": [
            {"city": "London", "desks": 40},
            {"city": "Berlin", "desks": 3},
        ],
        "ceo": Employee("Grace", "exec", Address("Berlin", "DE"), []),
        "empty": {},
    }


def every_content(store: Store):
    """All content values across a store and its shards."""
    values = list(store.content.values())
    for shard in store.shards().values():
        values += every_content(shard)
    return values


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.data = org_data()
        self.unified = to_store(self.data)
        self.sharded = to_store(self.data, mode="sharded")

    def test_default_is_unified(self):
        self.assertEqual(Store().mode, "unified")
        self.assertEqual(self.unified.mode, "unified")
        self.assertEqual(self.unified.shards(), {})

    def test_rejects_unknown_mode(self):
        with self.assertRaises(ValueError):
            Store(mode="scattered")

    def test_both_modes_round_trip(self):
        self.assertEqual(store_value(self.unified), self.data)
        self.assertEqual(store_value(self.sharded), self.data)
        self.assertEqual(
            json.loads(store_to_json(self.sharded)),
            json.loads(store_to_json(self.unified)),
        )
        self.assertEqual(self.sharded["teams"]["web"]["lead"].address.city, "London")

    def test_unified_keeps_every_leaf_in_base_content(self):
        self.assertIsInstance(self.unified.structure["settings"], Node)
        burst = self.unified.structure["settings"].children["limits"].children["burst"]
        self.assertIsInstance(burst.children["cpu"], Ref)
        self.assertIn(8, self.unified.content.values())
        # repeated leaves stored once across all branches
        values = list(self.unified.content.values())
        for leaf in ("dev", "London", 3, True):
            self.assertEqual(values.count(leaf), 1, leaf)

    def test_sharded_gives_each_dict_and_list_its_own_store(self):
        s = self.sharded
        self.assertEqual(set(s.shards()), {"settings", "teams", "offices", "empty"})
        # scalars stay in the base store; dataclasses stay Nodes...
        self.assertIsInstance(s.structure["name"], Ref)
        self.assertIsInstance(s.structure["ceo"], Node)
        # ...but lists and dicts inside them are shards too, at any depth
        self.assertIsInstance(s.structure["ceo"].children["skills"], Store)
        offices = s.structure["offices"]
        self.assertIs(offices.kind, list)
        self.assertIsInstance(offices.structure[0], Store)
        self.assertEqual(offices[1], {"city": "Berlin", "desks": 3})

        settings = s.structure["settings"]
        self.assertIsInstance(settings, Store)
        self.assertEqual(settings.mode, "sharded")
        # recursion: nested dicts are shards of shards
        burst = settings.structure["limits"].structure["burst"]
        self.assertIsInstance(burst, Store)
        self.assertEqual(sorted(burst.content.values()), [True, 8])

        # base content only holds leaves of non-dict top-level values
        self.assertNotIn(8, s.content.values())
        self.assertNotIn("8Gi", s.content.values())
        self.assertIn("Acme", s.content.values())

        # each shard owns its leaves, so repeats appear once per shard
        self.assertGreater(every_content(s).count("London"), 1)

        # the empty dict is a real, empty shard
        self.assertEqual(len(s.structure["empty"]), 0)
        self.assertEqual(s["empty"], {})

    def test_sharded_set_and_delete(self):
        s = self.sharded.set("extra", {"a": {"b": 1}})
        self.assertIsInstance(s.structure["extra"].structure["a"], Store)
        self.assertEqual(s["extra"], {"a": {"b": 1}})
        self.assertNotIn("extra", self.sharded)  # immutable
        self.assertNotIn("extra", s.delete("extra"))

    def test_gc_in_both_modes(self):
        u = self.unified.delete("ceo").gc()
        self.assertNotIn("Grace", u.content.values())
        self.assertIn("London", u.content.values())  # still used by teams

        # gc recurses into shards: replace a shard's inner store, then gc
        s = self.sharded
        teams = s.structure["teams"].delete("web")
        stale = Store({**teams.structure}, {**teams.content, "junk": "x"}, "sharded")
        s = Store({**s.structure, "teams": stale}, s.content, "sharded").gc()
        self.assertNotIn("x", s.structure["teams"].content.values())
        self.assertEqual(s["teams"].keys(), {"platform"})

    def test_with_mode_converts_between_layouts(self):
        self.assertEqual(self.unified.with_mode("sharded"), self.sharded)
        self.assertEqual(self.sharded.with_mode("unified"), self.unified)

    def test_merge_keeps_left_mode(self):
        merged = self.sharded | to_store({"x": 1})
        self.assertEqual(merged.mode, "sharded")
        self.assertEqual(merged["x"], 1)


class ShowTests(unittest.TestCase):
    def test_draws_unified_and_sharded_trees(self):
        data = {"a": 1, "d": {"x": "hi", "inner": {"y": [2, 3]}}}
        unified = show(to_store(data), values=True)
        sharded = show(to_store(data, mode="sharded"))

        self.assertRegex(
            unified, r"^Store\[unified\] #[0-9a-f]{7} \(2 entries, 4 leaves\)"
        )
        self.assertIn("└── d: dict", unified)
        self.assertIn("    └── inner: dict", unified)
        self.assertIn("            ├── [0]: →", unified)
        self.assertIn("= 'hi'", unified)

        self.assertRegex(
            sharded, r"└── d: Store\[sharded\] #\w+ \(2 entries, 1 leaves\)"
        )
        self.assertRegex(
            sharded, r"    └── inner: Store\[sharded\] #\w+ \(1 entries, 0 leaves\)"
        )
        self.assertRegex(
            sharded, r"        └── y: Store\[sharded\] #\w+ \(2 entries, 2 leaves\)"
        )

    def test_lists_references_with_counts(self):
        data = {"a": "dev", "b": ["dev", "ops"], "d": {"x": "dev", "y": {"z": 1}}}
        unified = show(to_store(data))
        self.assertIn("references in <base> (3):", unified)
        self.assertRegex(unified, r"= 'dev'\s+×3")

        # unused content shows ×0 until gc
        stale = show(to_store(data).delete("a").delete("d"))
        self.assertRegex(stale, r"= 'dev'\s+×1")
        self.assertRegex(stale, r"= 1\s+×0")

        sharded = show(to_store(data, mode="sharded"))
        self.assertRegex(sharded, r"references in <base> \(1\):\n.*'dev'\s+×1")
        self.assertIn("references in <base>.b (2):", sharded)
        self.assertIn("references in <base>.d (1):", sharded)
        self.assertIn("references in <base>.d.y (1):", sharded)

    def test_can_hide_references(self):
        self.assertNotIn("references", show(to_store({"a": 1}), references=False))

    def test_can_hide_values(self):
        self.assertNotIn("=", show(to_store({"secret": "pw"}), values=False))


class GeneratedDataTests(unittest.TestCase):
    def test_generation_is_deterministic(self):
        self.assertEqual(generate(3, 3, seed=7), generate(3, 3, seed=7))
        self.assertNotEqual(generate(3, 3, seed=7), generate(3, 3, seed=8))

    def test_width_and_depth_scale_independently(self):
        by_width = [stats(generate(width=w, depth=2)) for w in (1, 4, 8)]
        by_depth = [stats(generate(width=2, depth=d)) for d in (1, 4, 8)]

        # width adds entries and nodes
        self.assertEqual(
            [len(generate(width=w, depth=2)) for w in (1, 4, 8)], [2, 8, 16]
        )
        self.assertEqual(
            [s["nodes"] for s in by_width], sorted(s["nodes"] for s in by_width)
        )

        # depth adds nesting, but not entries
        self.assertEqual({len(generate(width=2, depth=d)) for d in (1, 4, 8)}, {4})
        depths = [s["depth"] for s in by_depth]
        self.assertEqual(depths, sorted(depths))
        self.assertLess(depths[0], depths[-1])

    def test_ast_data_round_trips_in_both_modes(self):
        for width, depth in ((1, 1), (3, 3), (6, 2), (2, 6)):
            data = generate(width, depth, seed=width + depth)
            for mode in ("unified", "sharded"):
                with self.subTest(width=width, depth=depth, mode=mode):
                    store = to_store(data, mode=mode)
                    self.assertEqual(store_value(store), data)
                    self.assertEqual(json.loads(store_to_json(store)), data)

            # unified dedupes everything into one table; sharding repeats
            # leaves per shard, so it holds more content overall
            unified = to_store(data)
            sharded = to_store(data, mode="sharded")
            self.assertEqual(len(unified.content), stats(data)["unique_leaves"])
            self.assertGreater(len(every_content(sharded)), len(unified.content))


class FormatJsonTests(unittest.TestCase):
    def test_round_trips_and_respects_line_width(self):
        data = generate(width=3, depth=4, seed=1)
        text = format_json(data, width=60)
        self.assertEqual(json.loads(text), data)
        self.assertGreater(text.count("\n"), 100)
        self.assertLessEqual(max(map(len, text.splitlines())), 60)

    def test_short_containers_stay_on_one_line(self):
        data = {"tags": ["a", "b"], "empty": [], "nested": {"deep": {"x": 1}}}
        self.assertEqual(format_json(data), json.dumps(data))
        self.assertEqual(
            format_json(data, width=30),
            "{\n"
            '  "tags": ["a", "b"],\n'
            '  "empty": [],\n'
            '  "nested": {"deep": {"x": 1}}\n'
            "}",
        )

    def test_width_zero_matches_json_dumps_indent(self):
        data = {"a": [1, {"b": None}], "c": {}, "d": []}
        self.assertEqual(
            format_json(data, indent=4, width=0), json.dumps(data, indent=4)
        )

    def test_store_to_json_indent_option(self):
        store = to_store({"users": [User("Alice", ["admin"])], "n": 1})
        self.assertNotIn("\n", store_to_json(store))
        pretty = store_to_json(store, indent=2, width=20)
        self.assertIn('\n  "users": [', pretty)
        self.assertEqual(json.loads(pretty), json.loads(store_to_json(store)))


@dataclass
class Point:
    x: int
    y: int


class HashTests(unittest.TestCase):
    def test_equal_data_has_equal_ids(self):
        for mode in ("unified", "sharded"):
            with self.subTest(mode=mode):
                a, b = to_store(org_data(), mode), to_store(org_data(), mode)
                self.assertEqual(a.id, b.id)
                self.assertEqual(len(a.id), 40)

    def test_any_change_at_any_depth_changes_the_id(self):
        base = to_store(org_data(), "sharded")
        data = org_data()
        data["settings"]["limits"]["burst"]["cpu"] = 9
        changed = to_store(data, "sharded")
        self.assertNotEqual(base.id, changed.id)
        # only the path to the change gets new ids; siblings keep theirs
        self.assertEqual(base.structure["teams"].id, changed.structure["teams"].id)
        self.assertNotEqual(
            base.structure["settings"].id, changed.structure["settings"].id
        )

    def test_leaf_keys_keep_types_apart(self):
        keys = {leaf_key(v) for v in (1, 1.0, True, "1", b"1", None, 0, False)}
        self.assertEqual(len(keys), 8)

    def test_dict_order_is_part_of_the_state(self):
        self.assertNotEqual(
            to_store({"a": 1, "b": 2}).id, to_store({"b": 2, "a": 1}).id
        )

    def test_garbage_content_does_not_change_the_id(self):
        store = to_store({"a": 1, "b": 2})
        self.assertEqual(store.delete("b").id, store.delete("b").gc().id)

    def test_id_is_cached_and_new_stores_get_new_ids(self):
        store = to_store({"a": 1})
        self.assertIs(store.id, store.id)
        self.assertNotEqual(store.set("a", 2).id, store.id)


class ListStoreTests(unittest.TestCase):
    def test_list_root_behaves_as_index_mapping(self):
        store = to_store(["a", ["b", {"c": 1}]])
        self.assertIs(store.kind, list)
        self.assertEqual(store[1], ["b", {"c": 1}])
        self.assertEqual(list(store), [0, 1])
        self.assertIn(1, store)
        self.assertNotIn(2, store)
        self.assertNotIn("a", store)
        with self.assertRaises(KeyError):
            store[5]
        self.assertEqual(store.value(), ["a", ["b", {"c": 1}]])

    def test_list_updates(self):
        store = to_store(["a", "b"])
        self.assertEqual(store.append("c").value(), ["a", "b", "c"])
        self.assertEqual(store.extend(["c", "d"]).value(), ["a", "b", "c", "d"])
        self.assertEqual(store.set(0, "z").value(), ["z", "b"])
        self.assertEqual(store.delete(0).value(), ["b"])
        self.assertEqual((store | to_store(["c"])).value(), ["a", "b", "c"])
        with self.assertRaises(IndexError):
            store.set(5, "x")
        with self.assertRaises(TypeError):
            store | to_store({"a": 1})

    def test_sharded_lists_are_stores_down_to_the_strings(self):
        store = to_store(["x", ["y", ["z"]]], "sharded")
        inner = store.structure[1]
        self.assertIsInstance(inner, Store)
        self.assertIsInstance(inner.structure[1], Store)
        self.assertEqual(inner.structure[1].content.popitem()[1], "z")

    def test_non_containers_are_rejected(self):
        with self.assertRaises(TypeError):
            to_store("just a string")


class SerializationTests(unittest.TestCase):
    def cases(self):
        yield {
            "scalars": [1, 1.0, True, None, "1", b"\x00\xff"],
            "point": Point(1, 2),
            "nested": {"a": {"b": [{"c": 3}]}, "order": {"z": 1, "a": 2}},
        }
        yield ["a", ["b", "c"], [], {}]
        yield generate(width=3, depth=3)

    def test_objects_round_trip_in_both_modes(self):
        for data in self.cases():
            for mode in ("unified", "sharded"):
                with self.subTest(mode=mode):
                    store = to_store(data, mode)
                    back = from_objects(to_objects(store).__getitem__, store.id)
                    self.assertEqual(back, store)
                    self.assertEqual(back.id, store.id)
                    self.assertEqual(back.value(), data)

    def test_every_object_is_named_by_its_hash(self):
        from fancy.store import digest

        objects = to_objects(to_store(org_data(), "sharded"))
        self.assertTrue(all(digest(obj) == oid for oid, obj in objects.items()))

    def test_children_come_before_parents(self):
        store = to_store({"a": [1, {"b": 2}]}, "sharded")
        order = list(to_objects(store))
        self.assertEqual(order[-1], store.id)
        self.assertLess(order.index(store.structure["a"].id), order.index(store.id))

    def test_shared_subtrees_are_one_object(self):
        same = ["x", "y"]
        objects = to_objects(
            to_store({"a": same, "b": same, "c": [same, same]}, "sharded")
        )
        # root + c + one shared list + 2 leaves
        self.assertEqual(len(objects), 5)

    def test_archive_is_self_contained_and_verified(self):
        store = to_store(org_data(), "sharded")
        data = json.loads(
            json.dumps(archive(store))
        )  # survives a trip through JSON text
        self.assertEqual(unarchive(data), store)
        oid = next(k for k, o in data["objects"].items() if o.get("value") == "London")
        data["objects"][oid]["value"] = "Paris"
        with self.assertRaisesRegex(ValueError, "corrupt"):
            unarchive(data)

    def test_unserializable_leaves_are_rejected(self):
        with self.assertRaises(TypeError):
            to_objects(to_store({"s": {1, 2}}))


class DiffTests(unittest.TestCase):
    def test_equal_stores_have_no_changes(self):
        self.assertEqual(diff(to_store(org_data()), to_store(org_data())), [])

    def test_finds_changes_at_any_depth(self):
        old = org_data()
        new = org_data()
        new["settings"]["limits"]["burst"]["cpu"] = 16
        new["teams"]["web"]["oncall"].append({"who": "Kim", "days": 1})
        del new["empty"]
        new["motto"] = "ship it"
        for mode in ("unified", "sharded"):
            with self.subTest(mode=mode):
                result = diff(to_store(old, mode), to_store(new, mode))
                self.assertEqual(
                    result,
                    [
                        Change(
                            ("settings", "limits", "burst", "cpu"), "changed", 8, 16
                        ),
                        Change(
                            ("teams", "web", "oncall", 2),
                            "added",
                            new={"who": "Kim", "days": 1},
                        ),
                        Change(("empty",), "removed", old={}),
                        Change(("motto",), "added", new="ship it"),
                    ],
                )

    def test_list_items_are_aligned_not_shifted(self):
        old = to_store(["a\n", "b\n", "c\n", "d\n"])
        new = to_store(["a\n", "new\n", "b\n", "c\n"])
        self.assertEqual(
            diff(old, new),
            [
                Change((1,), "added", new="new\n"),
                Change((3,), "removed", old="d\n"),
            ],
        )

    def test_dataclasses_compare_by_field(self):
        old = to_store({"p": Point(1, 2)})
        new = to_store({"p": Point(1, 3)})
        self.assertEqual(diff(old, new), [Change(("p", "y"), "changed", 2, 3)])

    def test_works_across_modes_and_type_changes(self):
        old = to_store({"a": [1, 2], "b": "text"}, "unified")
        new = to_store({"a": [1, 3], "b": ["now", "a", "list"]}, "sharded")
        self.assertEqual(
            format_changes(diff(old, new)),
            "~ a[1]: 2 -> 3\n~ b: 'text' -> ['now', 'a', 'list']",
        )

    def test_skips_equal_subtrees_without_reading_them(self):
        big = {f"k{i}": {"deep": [i, {"x": i}]} for i in range(200)}
        old = to_store({"big": big, "v": 1}, "sharded")
        new = to_store({"big": big, "v": 2}, "sharded")
        # poison the shared subtree: if diff looked inside, it would fail
        poisoned = Store(
            {**new.structure, "big": Store({}, {}, "sharded")}, new.content, "sharded"
        )
        object.__setattr__(poisoned.structure["big"], "id", old.structure["big"].id)
        self.assertEqual(diff(old, poisoned), [Change(("v",), "changed", 1, 2)])


if __name__ == "__main__":
    unittest.main()
