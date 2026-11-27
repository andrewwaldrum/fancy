import json
import unittest
from dataclasses import dataclass

from gen_data import generate, stats
from store import Node, Ref, Store, dict_to_store, format_json, show, store_to_dict, store_to_json


@dataclass
class User:
    name: str
    tags: list[str]


class ToJsonTests(unittest.TestCase):
    def test_serializes_nested_dataclasses_and_json_values(self):
        store = dict_to_store(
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
        store = dict_to_store({"value": {1, 2}})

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
        self.unified = dict_to_store(self.data)
        self.sharded = dict_to_store(self.data, mode="sharded")

    def test_default_is_unified(self):
        self.assertEqual(Store().mode, "unified")
        self.assertEqual(self.unified.mode, "unified")
        self.assertEqual(self.unified.shards(), {})

    def test_rejects_unknown_mode(self):
        with self.assertRaises(ValueError):
            Store(mode="scattered")

    def test_both_modes_round_trip(self):
        self.assertEqual(store_to_dict(self.unified), self.data)
        self.assertEqual(store_to_dict(self.sharded), self.data)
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

    def test_sharded_gives_each_dict_its_own_store(self):
        s = self.sharded
        self.assertEqual(set(s.shards()), {"settings", "teams", "empty"})
        # non-dict values stay in the base store
        self.assertIsInstance(s.structure["name"], Ref)
        self.assertIsInstance(
            s.structure["offices"], Node
        )  # list of dicts: not sharded
        self.assertIsInstance(s.structure["ceo"], Node)  # dataclass: not sharded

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
        merged = self.sharded | dict_to_store({"x": 1})
        self.assertEqual(merged.mode, "sharded")
        self.assertEqual(merged["x"], 1)


class ShowTests(unittest.TestCase):
    def test_draws_unified_and_sharded_trees(self):
        data = {"a": 1, "d": {"x": "hi", "inner": {"y": [2, 3]}}}
        unified = show(dict_to_store(data), values=True)
        sharded = show(dict_to_store(data, mode="sharded"))

        self.assertTrue(unified.startswith("Store[unified] (2 entries, 4 leaves)"))
        self.assertIn("└── d: dict", unified)
        self.assertIn("    └── inner: dict", unified)
        self.assertIn("            ├── [0]: →", unified)
        self.assertIn("= 'hi'", unified)

        self.assertIn("└── d: Store[sharded] (2 entries, 1 leaves)", sharded)
        self.assertIn("    └── inner: Store[sharded] (1 entries, 2 leaves)", sharded)

    def test_lists_references_with_counts(self):
        data = {"a": "dev", "b": ["dev", "ops"], "d": {"x": "dev", "y": {"z": 1}}}
        unified = show(dict_to_store(data))
        self.assertIn("references in <base> (3):", unified)
        self.assertRegex(unified, r"= 'dev'\s+×3")

        # unused content shows ×0 until gc
        stale = show(dict_to_store(data).delete("a").delete("d"))
        self.assertRegex(stale, r"= 'dev'\s+×1")
        self.assertRegex(stale, r"= 1\s+×0")

        sharded = show(dict_to_store(data, mode="sharded"))
        self.assertIn("references in <base> (2):", sharded)
        self.assertRegex(sharded, r"<base> \(2\):\n.*'dev'\s+×2")
        self.assertIn("references in <base>.d (1):", sharded)
        self.assertIn("references in <base>.d.y (1):", sharded)

    def test_can_hide_references(self):
        self.assertNotIn("references", show(dict_to_store({"a": 1}), references=False))

    def test_can_hide_values(self):
        self.assertNotIn("=", show(dict_to_store({"secret": "pw"}), values=False))


class GeneratedDataTests(unittest.TestCase):
    def test_generation_is_deterministic(self):
        self.assertEqual(generate(3, 3, seed=7), generate(3, 3, seed=7))
        self.assertNotEqual(generate(3, 3, seed=7), generate(3, 3, seed=8))

    def test_width_and_depth_scale_independently(self):
        by_width = [stats(generate(width=w, depth=2)) for w in (1, 4, 8)]
        by_depth = [stats(generate(width=2, depth=d)) for d in (1, 4, 8)]

        # width adds entries and nodes
        self.assertEqual([len(generate(width=w, depth=2)) for w in (1, 4, 8)], [2, 8, 16])
        self.assertEqual([s["nodes"] for s in by_width], sorted(s["nodes"] for s in by_width))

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
                    store = dict_to_store(data, mode=mode)
                    self.assertEqual(store_to_dict(store), data)
                    self.assertEqual(json.loads(store_to_json(store)), data)

            # unified dedupes everything into one table; sharding repeats
            # leaves per shard, so it holds more content overall
            unified = dict_to_store(data)
            sharded = dict_to_store(data, mode="sharded")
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
        self.assertEqual(format_json(data, indent=4, width=0), json.dumps(data, indent=4))

    def test_store_to_json_indent_option(self):
        store = dict_to_store({"users": [User("Alice", ["admin"])], "n": 1})
        self.assertNotIn("\n", store_to_json(store))
        pretty = store_to_json(store, indent=2, width=20)
        self.assertIn('\n  "users": [', pretty)
        self.assertEqual(json.loads(pretty), json.loads(store_to_json(store)))


if __name__ == "__main__":
    unittest.main()
