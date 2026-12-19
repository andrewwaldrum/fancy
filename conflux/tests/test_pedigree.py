"""Pedigree: a hash per definition that moves when anything it depends on
moves, scanned from Python source."""

import io
import platform
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from conflux.pedigree import empty, load, observe, pedigrees, save, scan
from conflux.pedigree.__main__ import main
from conflux.pedigree.link import UNKNOWN, index, match, needs

PKG = {
    "pkg/__init__.py": "from .core import helper\n",
    "pkg/core.py": '''
        """Core."""
        import hashlib
        from .base import Base

        LIMIT = 3

        def helper(x):
            """Docs don't count."""
            total = x + LIMIT  # comments don't either
            return total

        def user(y):
            return helper(y) * 2

        def far(z):
            return user(z)

        def alone():
            return hashlib.sha256(b"").hexdigest()

        def even(n):
            return n == 0 or odd(n - 1)

        def odd(n):
            return n != 0 and even(n - 1)

        class Thing(Base):
            def run(self):
                return self.step() + self.shared() + self.size

            def step(self):
                return helper(1)
    ''',
    "pkg/base.py": """
        class Base:
            def __init__(self):
                self.size = 1

            def shared(self):
                return 2
    """,
    "pkg/app.py": """
        from pkg import helper
        from pkg.core import *
        import missing_package_xyz

        def main():
            return helper(1) + far(2) + missing_package_xyz.go()
    """,
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name, text in PKG.items():
            self.write(name, text)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))

    def edit(self, name, old, new):
        path = self.root / name
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def scanned(self):
        return scan(self.root / "pkg")

    def definitions(self):
        return {d.name: d for s in self.scanned() for d in s.definitions}


class ScanTests(Fixture):
    def test_names_and_kinds(self):
        found = self.definitions()
        kinds = {
            "pkg": "module",
            "pkg.core": "module",
            "pkg.core.LIMIT": "value",
            "pkg.core.helper": "function",
            "pkg.core.Thing": "class",
            "pkg.core.Thing.run": "method",
        }
        for name, kind in kinds.items():
            self.assertEqual(found[name].kind, kind, name)
        self.assertIn("pkg.core.Thing.run", found["pkg.core.Thing"].members)
        self.assertEqual(found["pkg.core.Thing"].bases, ("pkg.base.Base",))

    def test_formatting_comments_and_docs_dont_count(self):
        before = self.definitions()["pkg.core.helper"].content
        self.edit(
            "pkg/core.py", "    total = x + LIMIT", "    total = (x\n      + LIMIT)"
        )
        self.edit("pkg/core.py", "Docs don't count.", "Other docs.")
        self.assertEqual(self.definitions()["pkg.core.helper"].content, before)
        self.edit("pkg/core.py", "+ LIMIT)", "- LIMIT)")
        self.assertNotEqual(self.definitions()["pkg.core.helper"].content, before)

    def test_refs_skip_locals_and_resolve_imports(self):
        found = self.definitions()
        self.assertEqual(found["pkg.core.helper"].refs, {"pkg.core.LIMIT"})
        self.assertEqual(found["pkg.core.alone"].refs, {"hashlib.sha256"})
        self.assertEqual(
            found["pkg.core.Thing.run"].refs,
            {"pkg.core.Thing.step", "pkg.core.Thing.shared", "pkg.core.Thing.size"},
        )


class LinkTests(Fixture):
    def test_match_follows_reexports_bases_and_stars(self):
        idx = index(self.scanned())
        self.assertEqual(match(idx, "pkg.helper"), "pkg.core.helper")
        self.assertEqual(match(idx, "pkg.core.Thing.shared"), "pkg.base.Base.shared")
        self.assertEqual(match(idx, "pkg.core.Thing.size"), "pkg.base.Base.__init__")
        self.assertEqual(match(idx, "pkg.app.far"), "pkg.core.far")
        self.assertIsNone(match(idx, "elsewhere.thing"))

    def test_needs(self):
        found = self.definitions()
        idx = index(self.scanned())
        main_needs = needs(idx, found["pkg.app.main"])
        self.assertEqual(main_needs.internal, {"pkg.core.helper", "pkg.core.far"})
        self.assertEqual(main_needs.external, {"missing_package_xyz"})
        self.assertEqual(needs(idx, found["pkg.core.alone"]).external, {"python"})


class ObserveTests(Fixture):
    def observed(self, pedigree=None):
        pedigree = pedigree or empty()
        return pedigree, observe(pedigree, self.scanned())

    def test_versions_are_domains(self):
        pedigree, _ = self.observed()
        values = pedigree.domains.value
        helper = self.definitions()["pkg.core.helper"]
        self.assertEqual(values["pkg.core.helper"]["value"], helper.content)
        self.assertEqual(values["pkg.core.helper"]["kind"], "function")
        self.assertEqual(values["python"]["value"], platform.python_version())
        self.assertEqual(values["missing_package_xyz"]["value"], UNKNOWN)

    def test_pins(self):
        pedigree, _ = self.observed()
        nodes = pedigree.nodes
        self.assertEqual(
            nodes["pkg.core.user"].depends,
            {"pkg.core.helper": nodes["pkg.core.helper"].digest},
        )
        self.assertEqual(
            nodes["pkg.core.alone"].depends, {"python": platform.python_version()}
        )

    def test_a_change_moves_everything_that_depends_on_it(self):
        pedigree, _ = self.observed()
        before = pedigrees(pedigree)
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")
        moved = {m.name: m for m in observe(pedigree, self.scanned())}
        expected = {
            "pkg.core.helper",  # its code
            "pkg.core.user",  # uses helper
            "pkg.core.far",  # uses user
            "pkg.core.Thing.step",
            "pkg.core.Thing.run",  # uses step
            "pkg.core.Thing",  # holds them
            "pkg.core",  # holds all of it
            "pkg.app.main",  # through a re-export and a star import
            "pkg.app",
        }
        self.assertEqual(set(moved), expected)
        self.assertTrue(moved["pkg.core.helper"].content)
        self.assertFalse(moved["pkg.core.far"].content)
        self.assertEqual(set(moved["pkg.core.far"].pins), {"pkg.core.user"})
        after = pedigrees(pedigree)
        self.assertEqual(before["pkg.core.alone"], after["pkg.core.alone"])
        self.assertEqual(before["pkg.base.Base"], after["pkg.base.Base"])

    def test_a_cycle_moves_together(self):
        pedigree, _ = self.observed()
        self.edit("pkg/core.py", "n != 0 and", "n > 0 and")
        moved = {m.name for m in observe(pedigree, self.scanned())}
        self.assertTrue({"pkg.core.even", "pkg.core.odd"} <= moved)

    def test_new_and_gone(self):
        pedigree, _ = self.observed()
        self.write("pkg/extra.py", "def more():\n    return 1\n")
        moved = {m.name: m for m in observe(pedigree, self.scanned())}
        self.assertIsNone(moved["pkg.extra.more"].before)
        (self.root / "pkg/extra.py").unlink()
        moved = {m.name: m for m in observe(pedigree, self.scanned())}
        self.assertIsNone(moved["pkg.extra.more"].after)
        self.assertNotIn("pkg.extra.more", pedigree.nodes)
        self.assertNotIn("pkg.extra.more", pedigree.domains.value)

    def test_save_and_load(self):
        pedigree, _ = self.observed()
        path = self.root / "ped.json"
        save(pedigree, path)
        again = load(path)
        self.assertEqual(pedigrees(again), pedigrees(pedigree))
        self.assertEqual(observe(again, self.scanned()), [])

    def test_replicas_agree(self):
        a, _ = self.observed(empty("a"))
        b, _ = self.observed(empty("b"))
        self.assertEqual(pedigrees(a), pedigrees(b))
        node = b.nodes["pkg.core.user"]
        node.sync(a.nodes["pkg.core.user"])
        self.assertEqual(node.digest, a.nodes["pkg.core.user"].digest)


class CommandTests(Fixture):
    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(a) for a in args])
        return code, out.getvalue()

    def test_list_state_and_show(self):
        pkg, state = self.root / "pkg", self.root / "ped.json"
        code, out = self.run_main(pkg)
        self.assertEqual(code, 0)
        self.assertIn("pkg.core.helper", out)
        self.assertIn("core.py:", out)
        self.run_main(pkg, "--state", state)
        self.assertEqual(self.run_main(pkg, "--state", state)[1], "unchanged\n")
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")
        out = self.run_main(pkg, "--state", state)[1]
        self.assertRegex(out, r"-> \w+ .*pkg\.core\.helper  \(code\)")
        self.assertRegex(out, r"pkg\.core\.far  \(pkg\.core\.user\)")
        out = self.run_main(pkg, "--show", "pkg.core.user")[1]
        self.assertRegex(out, r"function .*pkg\.core\.helper")
