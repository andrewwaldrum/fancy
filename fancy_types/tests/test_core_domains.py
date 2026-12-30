"""Domains over the core's rules: registered kinds, computed values,
malformed declarations, and the line format."""

from __future__ import annotations

import time
import unittest
import pytest

from fancy_types import domains
from fancy_types.domains import (
    Domain,
    DomainError,
    KindRule,
    check_domain,
    check_domain_path,
    configuration_id,
    configure,
    dump_domains,
    parse_domains,
    parse_declared_value,
    domain_line,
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
            check_domain(Domain("p", "place"))
        with self.assertRaises(DomainError):
            check_domain(Domain("p", "place", path="x", value=1))
        self.assertEqual(check_domain(Domain("p", "place", path="./x/")).path, "x")

    def test_an_unknown_kind_is_meta(self):
        self.assertEqual(check_domain(Domain("p", "plugin-thing", path="x")).path, "x")
        with self.assertRaises(DomainError):
            check_domain(Domain("p", "external", path="x"))


class DeclarationTests(unittest.TestCase):
    def test_lines_round_trip(self):
        declared = [
            Domain("numpy", "external", source="pypi", value="1.26.4"),
            Domain("docs", "meta", value={"v": [1, 2.5, None]}),
            Domain("empty", "meta"),
        ]
        self.assertEqual(
            parse_domains(dump_domains(declared)), sorted(declared, key=domain_line)
        )
        self.assertEqual(domain_line(Domain("a", "meta")), '{"kind":"meta","name":"a"}')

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
                parse_domains(text, "f")
            self.assertIn(message, str(caught.exception))
        self.assertEqual(parse_domains("\n\n"), [])

    def test_paths(self):
        self.assertEqual(check_domain_path("a//b/./"), "a/b")
        self.assertEqual(check_domain_path(""), ".")
        for bad in ["/a", "a/../b"]:
            with self.assertRaises(DomainError):
                check_domain_path(bad)

    def test_values_must_be_json(self):
        with self.assertRaises(DomainError):
            check_domain(Domain("a", "meta", value=object()))

    def test_typed_values(self):
        self.assertEqual(parse_declared_value("1.2"), "1.2")
        self.assertEqual(parse_declared_value("null"), None)
        self.assertEqual(parse_declared_value('{"a": [1]}'), {"a": [1]})
        self.assertEqual(parse_declared_value("[bad"), "[bad")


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
        self.assertTrue(equation.is_conflict)
        self.assertEqual(equation.candidates, (1, 2))
        self.assertEqual(
            configuration_id(configure(declared)), configuration_id(configure(declared))
        )
        self.assertNotEqual(
            configuration_id(configure(declared)),
            configuration_id(configure(declared[:1])),
        )
        self.assertEqual(configure([]), ())

    @pytest.mark.performance
    def test_performance(self):
        declared = [Domain(f"d{i}", "meta", value=i) for i in range(10_000)]
        started = time.perf_counter()
        configuration_id(configure(parse_domains(dump_domains(declared))))
        elapsed = time.perf_counter() - started
        print(f"\n10k domains, dump + parse + configure + id: {elapsed * 1e3:.0f} ms")
        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()


class ReadByAttributeTests(unittest.TestCase):
    """The core reads a domain's, an equation's and a kind rule's fields by
    attribute: anything with them will do, and one missing is said."""

    def test_anything_with_the_fields_is_a_domain(self):
        from types import SimpleNamespace

        plain = SimpleNamespace(
            name="numpy", kind="external", path=None, source="pypi", value="2.0"
        )
        self.assertEqual(
            domains.domain_line(plain),
            domains.domain_line(
                domains.Domain("numpy", "external", None, "pypi", "2.0")
            ),
        )
        self.assertEqual(domains.check_domain(plain).name, "numpy")

    def test_a_missing_field_is_said(self):
        from types import SimpleNamespace

        for broken in [
            SimpleNamespace(name="n", kind="meta", path=None, source=None),
            SimpleNamespace(name=1, kind="meta", path=None, source=None, value=1),
        ]:
            with self.assertRaises((AttributeError, TypeError), msg=broken):
                domains.dump_domains([broken])

    def test_a_kind_rule_of_your_own_is_read(self):
        rule = domains.KindRule(True, False, "a place, no value")
        domains.register_kind("place-for-a-test", rule)
        try:
            with self.assertRaises(domains.DomainError):
                domains.check_domain(
                    domains.Domain("p", "place-for-a-test")
                )  # needs a path
            placed = domains.check_domain(
                domains.Domain("p", "place-for-a-test", "a/c")
            )
            self.assertEqual(placed.path, "a/c")
        finally:
            del domains.KIND_RULES["place-for-a-test"]
