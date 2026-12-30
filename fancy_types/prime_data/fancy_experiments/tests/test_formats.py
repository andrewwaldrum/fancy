import json
import unittest

from fancy.formats import (
    Parsed,
    decode,
    encode,
    format_for_extension,
    format_of,
    text_of,
)
from fancy.store import diff_values, format_changes, split, to_store


class DecodeTests(unittest.TestCase):
    def roundtrip(self, data: bytes, fmt: str):
        value = decode(data, fmt)
        self.assertEqual(encode(value), data)
        return value

    def test_json_styles_are_detected_and_kept(self):
        obj = {"name": "é", "n": [1, 2.5, None, True], "empty": {}, "e": []}
        for kwargs in (
            {"indent": 2},
            {"indent": 4},
            {"indent": "\t"},
            {},
            {"separators": (",", ":")},
            {"indent": 2, "ensure_ascii": False},
        ):
            for newline in ("", "\n"):
                data = (json.dumps(obj, **kwargs) + newline).encode()
                value = self.roundtrip(data, "json")
                self.assertIsInstance(value, Parsed, kwargs)
                self.assertEqual(value.data, obj)

    def test_scalar_and_array_roots(self):
        self.assertEqual(self.roundtrip(b"3\n", "json").data, 3)
        self.assertEqual(self.roundtrip(b'["a", "b"]', "json").data, ["a", "b"])

    def test_lossy_parses_fall_back_to_text(self):
        for data in (
            b'{ "a" :1}\n',
            b'{"a": 1.50}',
            b'{"a": 1, "a": 2}',
            b"// c\n{}",
            b"[NaN]",
            b'{\n  "a": 1}',
            b"not json",
        ):
            self.assertIsInstance(self.roundtrip(data, "json"), list, data)

    def test_jsonl_csv_tsv(self):
        rows = self.roundtrip(b'{"a": 1}\n[2, 3]\n', "jsonl")
        self.assertEqual(rows.data, [{"a": 1}, [2, 3]])
        table = self.roundtrip(b'name,note\r\nbolt,"a, b"\r\n', "csv")
        self.assertEqual(table.data, [["name", "note"], ["bolt", "a, b"]])
        self.assertEqual(table.style["lineterminator"], "\r\n")
        self.assertEqual(
            self.roundtrip(b"a\tb\n1\t2\n", "tsv").data, [["a", "b"], ["1", "2"]]
        )
        self.assertIsInstance(
            self.roundtrip(b'a,"b\n', "csv"), list
        )  # unterminated quote

    def test_text_and_binary(self):
        self.assertEqual(self.roundtrip(b"a\nb", "text"), ["a\n", "b"])
        self.assertEqual(self.roundtrip(b"\xff{}", "json"), b"\xff{}")
        self.assertEqual(self.roundtrip(b"{}", "binary"), b"{}")
        with self.assertRaisesRegex(ValueError, "unknown format"):
            decode(b"", "yaml")

    def test_extensions_and_helpers(self):
        self.assertEqual(format_for_extension("a/b/C.JSON"), "json")
        self.assertEqual(format_for_extension("x.ndjson"), "jsonl")
        self.assertEqual(
            format_for_extension(".json"), "text"
        )  # a dotfile, not an extension
        self.assertEqual(format_for_extension("Makefile"), "text")
        value = decode(b'{"a": 1}', "json")
        self.assertEqual(format_of(value), "json")
        self.assertEqual(text_of(value), ['{"a": 1}'])


class StoreTests(unittest.TestCase):
    def test_parsed_is_a_node_not_a_dict_store(self):
        value = decode(b'{"a": {"b": 1}}', "json")
        store = to_store({"f.json": value, "dir": {"a": {"b": 1}}}, mode="sharded")
        self.assertNotIsInstance(store.children["f.json"], type(store))
        self.assertEqual(store.children["f.json"].kind, Parsed)
        self.assertIs(store.children["dir"].kind, dict)
        self.assertEqual(store["f.json"], value)
        # same data, same id, whether it sits in a file or a directory
        data_id = store.children["f.json"].children["data"].id
        self.assertEqual(data_id, store.children["dir"].id)

    def test_structural_diff(self):
        old = decode(b'{"port": 80, "tags": ["x", "y"]}', "json")
        new = decode(b'{"port": 8080, "tags": ["x", "z", "y"]}', "json")
        self.assertEqual(
            format_changes(diff_values(old.data, new.data)),
            "~ port: 80 -> 8080\n+ tags[1]: 'z'",
        )
        self.assertEqual(
            split(old, "sharded")[0].id,
            split(decode(encode(old), "json"), "sharded")[0].id,
        )


if __name__ == "__main__":
    unittest.main()
