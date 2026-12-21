"""Pedigree: a hash per definition that moves when anything it depends on
moves, scanned from Python source."""

import io
import platform
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from conflux.pedigree import empty, observe, pedigrees, scan
from conflux.pedigree import store as st
from conflux.pedigree.cli import main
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
            nodes["pkg.core.alone"].depends,
            {"python": f"python=={platform.python_version()}"},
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

    def test_a_move_moves_nothing_else(self):
        pedigree, _ = self.observed()
        before = pedigrees(pedigree)
        self.edit("pkg/core.py", "def user(y):\n    return helper(y) * 2\n", "")
        self.edit(
            "pkg/core.py",
            "from .base import Base\n",
            "from .base import Base\nfrom .more import user\n",
        )
        self.write(
            "pkg/more.py",
            "from .core import helper\n\ndef user(y):\n    return helper(y) * 2\n",
        )
        moved = {m.name: m for m in observe(pedigree, self.scanned())}
        self.assertEqual(moved["pkg.more.user"].was, "pkg.core.user")
        self.assertEqual(
            pedigree.nodes["pkg.more.user"].digest, before["pkg.core.user"]
        )
        self.assertNotIn("pkg.core.user", moved)  # reported as the move
        self.assertNotIn("pkg.core.far", moved)  # pins it under its new name
        self.assertEqual(
            pedigree.nodes["pkg.core.far"].depends,
            {"pkg.more.user": before["pkg.core.user"]},
        )
        self.assertIn("pkg.core", moved)  # its own code (the import) changed

    def test_replicas_agree(self):
        a, _ = self.observed(empty("a"))
        b, _ = self.observed(empty("b"))
        self.assertEqual(pedigrees(a), pedigrees(b))
        node = b.nodes["pkg.core.user"]
        node.sync(a.nodes["pkg.core.user"])
        self.assertEqual(node.digest, a.nodes["pkg.core.user"].digest)


class StoreTests(Fixture):
    def test_save_and_load(self):
        pedigree, pp = empty(), self.root / ".pp"
        observe(pedigree, self.scanned())
        st.save(pp, pedigree)
        again = st.load(pp)
        self.assertEqual(pedigrees(again), pedigrees(pedigree))
        self.assertEqual(again.domains.value, pedigree.domains.value)
        self.assertEqual(observe(again, self.scanned()), [])
        self.assertEqual(st.digests(pp), pedigrees(pedigree))
        self.assertEqual(st.load(self.root / "none").nodes, {})

    def test_events_are_appended_and_tags_are_booleans(self):
        pp = self.root / ".pp"
        st.add_event(pp, "ab12", st.Event("Tested.Unit", time=1))
        st.add_event(pp, ["ab12", "cd34"], st.Event("Dev.Good", time=2))
        self.assertEqual(st.tags(pp, "ab12"), {"Tested.Unit", "Dev.Good"})
        st.add_event(pp, "ab12", st.Event("Dev.Good", False, time=3))
        self.assertEqual(st.tags(pp, "ab12"), {"Tested.Unit"})
        self.assertEqual(len(st.events(pp, "ab12")), 3)
        self.assertEqual(len(st.event_path(pp, "ab12").read_text().splitlines()), 3)
        self.assertEqual(st.tags(pp, "cd34"), {"Dev.Good"})
        with self.assertRaises(st.StoreError):
            st.add_event(pp, "ab12", st.Event("not a tag"))

    def test_find(self):
        (self.root / ".git").mkdir()
        inner = self.root / "pkg"
        self.assertEqual(st.find(inner), (self.root / ".pp").resolve())
        (inner / ".pp").mkdir()
        self.assertEqual(st.find(inner), (inner / ".pp").resolve())
        custom = {"PEDIGREE_PP": str(self.root / "elsewhere")}
        self.assertEqual(st.chosen(custom, inner), (self.root / "elsewhere").resolve())
        self.assertEqual(st.chosen({}, inner), (inner / ".pp").resolve())


class CommandTests(Fixture):
    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main([str(a) for a in args])
        return code, out.getvalue()

    def test_list(self):
        code, out = self.run_main("list", self.root / "pkg")
        self.assertEqual(code, 0)
        self.assertIn("pkg.core.helper", out)
        self.assertIn("core.py:", out)

    def test_record_and_show(self):
        pkg, pp = self.root / "pkg", self.root / ".pp"
        self.run_main("record", pkg, "--pp", pp)
        self.assertEqual(self.run_main("record", pkg, "--pp", pp)[1], "unchanged\n")
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")
        out = self.run_main("record", pkg, "--pp", pp)[1]
        self.assertRegex(out, r"-> \w+ .*pkg\.core\.helper  \(code\)")
        self.assertRegex(out, r"pkg\.core\.far  \(pkg\.core\.user\)")
        out = self.run_main("show", "pkg.core.user", "--pp", pp)[1]
        self.assertRegex(out, r"function .*pkg\.core\.helper")
        self.assertIn("tags: -", out)
        self.assertEqual(self.run_main("show", "nope", "--pp", pp)[0], 1)

    def test_tags(self):
        pkg, pp = self.root / "pkg", self.root / ".pp"
        self.run_main("record", pkg, "--pp", pp)
        out = self.run_main(
            "tag", "Tested.Unit", "pkg.core.far", "--reach", "--pp", pp
        )[1]
        self.assertIn("tagged: Tested.Unit", out)
        found = self.run_main("find", "Tested.Unit", "--pp", pp)[1]
        names = {line.split()[-1] for line in found.splitlines()}
        self.assertEqual(
            names,
            {"pkg.core.far", "pkg.core.user", "pkg.core.helper", "pkg.core.LIMIT"},
        )
        self.run_main("tag", "Dev.Good", self.root / "pkg" / "base.py", "--pp", pp)
        found = self.run_main("find", "Dev.Good", "--pp", pp)[1]
        self.assertEqual(
            {l.split()[-1] for l in found.splitlines()},
            {
                "pkg.base",
                "pkg.base.Base",
                "pkg.base.Base.__init__",
                "pkg.base.Base.shared",
            },
        )
        self.run_main("untag", "Tested.Unit", "pkg.core.LIMIT", "--pp", pp)
        self.assertIn("tags: -", self.run_main("show", "pkg.core.LIMIT", "--pp", pp)[1])
        # A change moves helper and its users: their tags stay with the old code.
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")
        self.run_main("record", pkg, "--pp", pp)
        found = self.run_main("find", "Tested.Unit", "--pp", pp)[1]
        self.assertEqual(found, "")

    def test_tag_from_a_scan(self):
        pp = self.root / ".pp"
        out = self.run_main("tag", "Dev.Good", "--from", self.root / "pkg", "--pp", pp)[
            1
        ]
        self.assertIn("tagged: Dev.Good", out)
        self.run_main("record", self.root / "pkg", "--pp", pp)
        found = self.run_main("find", "Dev.Good", "--pp", pp)[1]
        self.assertIn("pkg.core.helper", found)


class VcsTests(Fixture):
    def test_init_makes_a_cit_store_and_writes_commit(self):
        from conflux.vcs import commands as cmd
        from conflux.vcs.history import log_order
        from conflux.vcs.repo import head_commit, init_repo, open_repo, work_paths

        project = init_repo(self.root)
        pp = self.root / ".pp"
        out = io.StringIO()
        with redirect_stdout(out):
            main(["init", "--pp", str(pp)])
            main(["record", str(self.root / "pkg"), "--pp", str(pp)])
            main(["tag", "Dev.Good", "--pp", str(pp)])
        self.assertIn("started", out.getvalue())
        store = open_repo(pp)
        self.assertEqual(store.root, pp.resolve())
        declared = [d for d in cmd.read_domains(project) if d.kind == "store"]
        self.assertEqual([(d.name, d.path) for d in declared], [("pedigree", ".pp")])
        commits = log_order(store.objects, head_commit(store))
        messages = [c.message for _, c in commits]
        self.assertEqual(len(messages), 3, messages)
        self.assertTrue(messages[0].startswith("tagged Dev.Good"))
        self.assertTrue(messages[1].startswith("record"))
        # The project doesn't carry the store's files.
        self.assertFalse(any(p.startswith(".pp") for p in work_paths(project)))
