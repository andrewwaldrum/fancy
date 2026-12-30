"""Domains: declarations, configurations, and the `cc domain` / `cc config` commands."""

import json
import unittest

from conflux.vcs import domains as dom
from fancy_data_store.objects import instance_id
from fancy_types.hashing import is_hash
from test_vcs_cli import Sandbox

FILES = {"src/a.py": "b1", "src/pkg/b.py": "b2", "docs/i.md": "b3", "top": "b4"}


class DeclarationTests(unittest.TestCase):
    def test_round_trip(self):
        domains = [
            dom.Domain("numpy", "external", source="pypi", value="1.26.4"),
            dom.Domain("src", "folder", path="src"),
            dom.Domain("project", "meta", value={"name": "x", "tags": [1, 2]}),
            dom.Domain("lib", "submodule", path="vendor/lib", value="c0ffee"),
        ]
        text = dom.dump_domains(domains)
        self.assertEqual(len(text.splitlines()), 4)
        self.assertEqual(
            sorted(dom.parse_domains(text), key=lambda d: d.name),
            sorted(domains, key=lambda d: d.name),
        )
        self.assertEqual(dom.dump_domains(dom.parse_domains(text)), text)

    def test_blank_lines_and_any_order(self):
        text = '\n{"kind":"meta","name":"b","value":1}\n\n{"kind":"meta","name":"a"}\n'
        self.assertEqual([d.name for d in dom.parse_domains(text)], ["b", "a"])

    def test_malformed_declarations(self):
        bad = [
            "not json",
            '{"name":"x"}',
            '{"name":"x","kind":"bad kind"}',
            '{"name":"x","kind":"store","path":".ii","value":"h"}',
            '{"name":"x","kind":"folder"}',
            '{"name":"x","kind":"folder","path":"../out"}',
            '{"name":"x","kind":"folder","path":"/abs"}',
            '{"name":"x","kind":"folder","path":"src","value":"h"}',
            '{"name":"x","kind":"external","path":"src"}',
            '{"name":"bad name","kind":"meta"}',
            '{"name":"x","kind":"meta","color":"red"}',
        ]
        for line in bad:
            with self.assertRaises(dom.DomainError, msg=line):
                dom.parse_domains(line)

    def test_any_word_is_a_kind(self):
        [d] = dom.parse_domains(
            '{"name":"x","kind":"planet","value":"mars","path":"p"}'
        )
        self.assertEqual(
            (d.kind, d.value), ("planet", "mars")
        )  # like meta, with a path

    def test_paths_are_normalized(self):
        [d] = dom.parse_domains('{"name":"s","kind":"folder","path":"src/./pkg/"}')
        self.assertEqual(d.path, "src/pkg")


class EditTests(unittest.TestCase):
    def setUp(self):
        self.domains = dom.add([], dom.Domain("numpy", "external", value="1.0"))

    def test_add_refuses_a_taken_name(self):
        with self.assertRaises(dom.DomainError):
            dom.add(self.domains, dom.Domain("numpy", "meta"))

    def test_assign_and_remove(self):
        set_ = dom.assign(self.domains, "numpy", "2.0")
        self.assertEqual(set_[0].value, "2.0")
        self.assertEqual(dom.remove(set_, "numpy"), [])
        for edit in (lambda: dom.assign([], "x", 1), lambda: dom.remove([], "x")):
            with self.assertRaises(dom.DomainError):
                edit()

    def test_folders_cant_be_assigned(self):
        domains = dom.add([], dom.Domain("src", "folder", path="src"))
        with self.assertRaises(dom.DomainError):
            dom.assign(domains, "src", "x")

    def test_assign_resolves_a_conflict(self):
        both = [*self.domains, dom.Domain("numpy", "external", value="2.0")]
        self.assertTrue(dom.configure(both, {})[0].is_conflict)
        self.assertFalse(
            dom.configure(dom.assign(both, "numpy", "3"), {})[0].is_conflict
        )


class ConfigurationTests(unittest.TestCase):
    def test_folder_values_are_subtree_instances(self):
        self.assertEqual(
            dom.folder_value("src", FILES),
            instance_id({"a.py": "b1", "pkg/b.py": "b2"}),
        )
        self.assertEqual(dom.folder_value(".", FILES), instance_id(FILES))
        self.assertEqual(dom.folder_value("nothing", FILES), instance_id({}))

    def test_a_folder_moves_only_with_its_files(self):
        domains = [
            dom.Domain("src", "folder", path="src"),
            dom.Domain("docs", "folder", path="docs"),
        ]
        before = dom.as_dict(dom.configure(domains, FILES))
        after = dom.as_dict(dom.configure(domains, {**FILES, "docs/i.md": "b9"}))
        self.assertEqual(before["src"], after["src"])
        self.assertNotEqual(before["docs"], after["docs"])

    def test_configuration_ids_depend_only_on_equations(self):
        a = [dom.Domain("x", "meta", value=1), dom.Domain("y", "external", value="2")]
        b = list(reversed(a))
        self.assertEqual(
            dom.configuration_id(dom.configure(a, {})),
            dom.configuration_id(dom.configure(b, {})),
        )
        c = dom.assign(a, "y", "3")
        self.assertNotEqual(
            dom.configuration_id(dom.configure(a, {})),
            dom.configuration_id(dom.configure(c, {})),
        )

    def test_equations(self):
        config = dom.configure(
            [
                dom.Domain("numpy", "external", value="1.2"),
                dom.Domain("p", "meta", value={"v": 1}),
                dom.Domain("s", "folder", path="src"),
            ],
            FILES,
        )
        texts = [dom.equation_text(e) for e in config]
        self.assertEqual(texts[0], "numpy=1.2")
        self.assertEqual(texts[1], 'p={"v":1}')
        self.assertRegex(texts[2], r"^s=[0-9a-f]{12}$")

    def test_conflicts_list_every_candidate(self):
        config = dom.configure(
            [
                dom.Domain("n", "external", value="1"),
                dom.Domain("n", "external", value="2"),
                dom.Domain("n", "external", value="1"),
            ],
            {},
        )
        [eq] = config
        self.assertEqual(eq.candidates, ("1", "2"))
        self.assertEqual(dom.equation_text(eq), "n=1 | 2")
        self.assertEqual(dom.as_dict(config), {"n": ["1", "2"]})

    def test_parse_value(self):
        self.assertEqual(dom.parse_declared_value("1.2"), "1.2")
        self.assertEqual(dom.parse_declared_value("3"), "3")
        self.assertEqual(dom.parse_declared_value('{"a": 1}'), {"a": 1})
        self.assertEqual(dom.parse_declared_value("[1]"), [1])
        self.assertEqual(dom.parse_declared_value("true"), True)
        self.assertEqual(dom.parse_declared_value("{oops"), "{oops")


class CliTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.write(f"{self.repo}/src/app.py", "print(1)\n")
        self.write(f"{self.repo}/docs/i.md", "# docs\n")

    def cc(self, *args, ok=True):
        return self.run_cc(self.repo, *args, ok=ok)

    def config(self, rev="work"):
        return json.loads(self.cc("config", rev, "--json"))

    def test_declare_and_configure(self):
        self.cc("domain", "add", "project", "meta", "--value", '{"name": "demo"}')
        self.cc("domain", "add", "src", "folder", "--path", "src")
        self.cc(
            "domain", "add", "numpy", "external", "--source", "pypi", "--value", "1.26"
        )
        listed = self.cc("domain").splitlines()
        self.assertEqual(
            [line.split()[0] for line in listed], ["numpy", "project", "src"]
        )
        self.assertIn("?? domains.jsonl", self.cc("status", "-s"))
        project = self.config()["domains"]
        self.assertEqual(
            project["numpy"], {"kind": "external", "source": "pypi", "value": "1.26"}
        )
        self.assertEqual(project["project"]["value"], {"name": "demo"})
        self.assertTrue(is_hash(project["src"]["value"]))
        out = self.cc("config")
        self.assertIn("numpy=1.26", out)
        self.assertIn('project={"name":"demo"}', out)

    def test_folder_path_relative_to_where_you_are(self):
        self.run_cc(
            f"{self.repo}/src", "domain", "add", "here", "folder", "--path", "."
        )
        self.assertEqual(self.config()["domains"]["here"]["path"], "src")
        self.run_cc(
            f"{self.repo}/src", "domain", "add", "root", "folder", "--path", ".."
        )
        self.assertEqual(self.config()["domains"]["root"]["path"], ".")

    def test_configuration_of_a_revision(self):
        self.cc("domain", "add", "numpy", "external", "--value", "1")
        self.cc("add", ".")
        self.cc("commit", "-m", "declare")
        self.cc("domain", "set", "numpy", "2")
        self.assertEqual(self.config("HEAD")["domains"]["numpy"]["value"], "1")
        self.assertEqual(self.config()["domains"]["numpy"]["value"], "2")
        self.assertNotEqual(
            self.config("HEAD")["configuration"], self.config()["configuration"]
        )

    def test_submodules(self):
        self.write(f"{self.repo}/vendor/lib/lib.py", "v1\n")
        self.run_cc(f"{self.repo}/vendor/lib", "init")
        self.run_cc(f"{self.repo}/vendor/lib", "add", "lib.py")
        self.run_cc(f"{self.repo}/vendor/lib", "commit", "-m", "lib")
        status = self.cc("status", "-s")
        self.assertNotIn("vendor", status)  # its files belong to it
        self.cc("domain", "add", "gone", "submodule", "--path", "vendor/gone")
        self.assertIn("vendor/gone is missing", self.cc("config"))
        self.assertIn("no commit to pin", self.cc("domain", "pin", "gone", ok=False))
        self.cc("domain", "add", "lib", "submodule", "--path", "vendor/lib")
        self.cc("domain", "pin", "lib")
        pinned = self.config()["domains"]["lib"]["value"]
        self.assertTrue(is_hash(pinned))
        self.assertNotIn("cit domain pin", self.cc("config"))
        self.write(f"{self.repo}/vendor/lib/lib.py", "v2\n")
        self.run_cc(f"{self.repo}/vendor/lib", "commit", "-am", "v2")
        self.assertIn("cit domain pin lib", self.cc("config"))
        self.cc("domain", "pin", "lib")
        self.assertNotEqual(self.config()["domains"]["lib"]["value"], pinned)
        self.assertIn("no submodule", self.cc("domain", "pin", "nope", ok=False))

    def test_concurrent_assignments_merge_into_a_conflict(self):
        self.cc("domain", "add", "numpy", "external", "--value", "1")
        self.cc("domain", "add", "pandas", "external", "--value", "1")
        self.cc("add", ".")
        self.cc("commit", "-m", "declare")
        self.cc("branch", "other")
        self.cc("domain", "set", "numpy", "2")
        self.cc("commit", "-am", "numpy 2")
        self.cc("checkout", "other")
        self.cc("domain", "set", "numpy", "3")
        self.cc("domain", "set", "pandas", "9")
        self.cc("commit", "-am", "numpy 3, pandas 9")
        self.cc("merge", "main")
        project = self.config()["domains"]
        self.assertTrue(project["numpy"]["conflict"])
        self.assertEqual(sorted(project["numpy"]["value"]), ["2", "3"])
        self.assertEqual(
            project["pandas"]["value"], "9"
        )  # different domain: no conflict
        self.assertIn("conflict: cit domain set numpy", self.cc("config"))
        self.cc("domain", "set", "numpy", "3")
        self.assertEqual(
            self.config()["domains"]["numpy"], {"kind": "external", "value": "3"}
        )

    def test_usage_and_errors(self):
        self.assertIn("usage", self.cc("domain", "add", "x", ok=False))
        self.assertIn(
            "invalid domain name",
            self.cc("domain", "add", "bad name", "meta", ok=False),
        )
        self.cc("domain", "add", "x", "meta")
        self.assertIn("already exists", self.cc("domain", "add", "x", "meta", ok=False))
        self.assertIn("needs a path", self.cc("domain", "add", "f", "folder", ok=False))
        self.assertIn("no domain", self.cc("domain", "set", "nope", "1", ok=False))
        self.write(f"{self.repo}/domains.jsonl", "garbage\n")
        self.assertIn("line 1", self.cc("config", ok=False))

    def test_domain_edits_are_journaled_and_undoable(self):
        self.cc("domain", "add", "x", "meta", "--value", "1")
        self.cc("domain", "set", "x", "2")
        self.cc("undo")
        self.assertEqual(self.config()["domains"]["x"]["value"], "1")


if __name__ == "__main__":
    unittest.main()


class DomainsValueTests(unittest.TestCase):
    def test_declare_sync_assign_remove(self):
        from fancy_types.domains import Domains, as_dict

        a, b = Domains(replica="a"), Domains(replica="b")
        a.declare(dom.Domain("numpy", "external", value="1.26"))
        b.declare([dom.Domain("docs", "folder", path="docs/")])
        a.sync_changes(b)
        self.assertEqual(b.get("docs").path, "docs")
        a.assign("numpy", "2.0")
        changes = len(a.changes())
        a.declare(dom.Domain("numpy", "external", value="2.0"))  # no edit
        self.assertEqual(len(a.changes()), changes)
        b.sync_changes(a)
        self.assertEqual(as_dict(b.configuration()), {"docs": None, "numpy": "2.0"})
        b.remove(["docs", "nope"])
        self.assertEqual([d.name for d in b.declared()], ["numpy"])
        with self.assertRaises(dom.DomainError):
            b.assign("docs", 1)
        with self.assertRaises(dom.DomainError):
            b.declare(dom.Domain("bad name", "meta"))
