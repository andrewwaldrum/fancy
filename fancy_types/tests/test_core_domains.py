"""Domains over the core's rules: registered kinds, computed values,
malformed declarations, and the line format."""

from __future__ import annotations

import time
import unittest

from fancy_types import domains
from fancy_types.domains import (
    Domain,
    DomainError,
    KindRule,
    check,
    check_path,
    configuration_id,
    configure,
    dump,
    parse,
    parse_value,
    to_line,
)


class KindTests(unittest.TestCase):
    def setUp(self):
        self.saved = dict(domains.KIND_RULES)
        domains.register_kind("place", KindRule(True, False, "a place"))

    def tearDown(self):
        domains.KIND_RULES.clear()
        domains.KIND_RULES.update(self.saved)

    def test_a_registered_kind_is_checked_by_its_rule(self):
        with self.assertRaises(DomainError):
            check(Domain("p", "place"))
        with self.assertRaises(DomainError):
            check(Domain("p", "place", path="x", value=1))
        self.assertEqual(check(Domain("p", "place", path="./x/")).path, "x")

    def test_an_unknown_kind_is_meta(self):
        self.assertEqual(check(Domain("p", "plugin-thing", path="x")).path, "x")
        with self.assertRaises(DomainError):
            check(Domain("p", "external", path="x"))


class DeclarationTests(unittest.TestCase):
    def test_lines_round_trip(self):
        declared = [
            Domain("numpy", "external", source="pypi", value="1.26.4"),
            Domain("docs", "meta", value={"v": [1, 2.5, None]}),
            Domain("empty", "meta"),
        ]
        self.assertEqual(parse(dump(declared)), sorted(declared, key=to_line))
        self.assertEqual(to_line(Domain("a", "meta")), '{"kind":"meta","name":"a"}')

    def test_malformed_lines_name_their_line(self):
        for text, message in [
            ('{"name":"a","kind":"meta"}\n{', "f line 2"),
            ('{"name":"a"}', "missing field"),
            ('{"name":"a","kind":"meta","x":1}', "unknown field"),
            ('{"name":"a b","kind":"meta"}', "invalid domain name"),
            ('{"name":"a\\n","kind":"meta"}', "invalid domain name"),
            ("[]", "JSON object"),
        ]:
            with self.assertRaises(DomainError) as caught:
                parse(text, "f")
            self.assertIn(message, str(caught.exception))
        self.assertEqual(parse("\n\n"), [])

    def test_paths(self):
        self.assertEqual(check_path("a//b/./"), "a/b")
        self.assertEqual(check_path(""), ".")
        for bad in ["/a", "a/../b"]:
            with self.assertRaises(DomainError):
                check_path(bad)

    def test_values_must_be_json(self):
        with self.assertRaises(DomainError):
            check(Domain("a", "meta", value=object()))

    def test_typed_values(self):
        self.assertEqual(parse_value("1.2"), "1.2")
        self.assertEqual(parse_value("null"), None)
        self.assertEqual(parse_value('{"a": [1]}'), {"a": [1]})
        self.assertEqual(parse_value("[bad"), "[bad")


class ConfigurationTests(unittest.TestCase):
    def test_computed_values_see_the_domain(self):
        declared = [Domain("src", "meta", value="x"), Domain("lib", "meta")]
        found = configure(declared, lambda d: f"{d.name}:{d.value}")
        self.assertEqual([e.value for e in found], ["lib:None", "src:x"])

    def test_a_failing_value_of_raises(self):
        def broken(domain):
            raise RuntimeError("no")

        with self.assertRaises(RuntimeError):
            configure([Domain("a", "meta")], broken)

    def test_conflicts_and_ids(self):
        declared = [Domain("a", "meta", value=1), Domain("a", "meta", value=2)]
        (equation,) = configure(declared)
        self.assertTrue(equation.conflict)
        self.assertEqual(equation.candidates, (1, 2))
        self.assertEqual(
            configuration_id(configure(declared)), configuration_id(configure(declared))
        )
        self.assertNotEqual(
            configuration_id(configure(declared)),
            configuration_id(configure(declared[:1])),
        )
        self.assertEqual(configure([]), ())

    def test_performance(self):
        declared = [Domain(f"d{i}", "meta", value=i) for i in range(10_000)]
        started = time.perf_counter()
        configuration_id(configure(parse(dump(declared))))
        elapsed = time.perf_counter() - started
        print(f"\n10k domains, dump + parse + configure + id: {elapsed * 1e3:.0f} ms")
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
