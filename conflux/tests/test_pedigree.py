"""Pedigree: a hash per definition that moves when anything it depends on
moves, scanned from Python source."""

import io
import platform
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from fancy_types.hashing import json_hash

from conflux.pedigree import empty, observe, pedigrees, scan
from conflux.pedigree import store as st
from conflux.pedigree import workbook as wb
from conflux.pedigree.scan import scan_python_files
from conflux.pedigree.cli import main
from conflux.pedigree.link import UNKNOWN, index, match, needs
from sources import python_path

AB12, CD34 = json_hash("ab12"), json_hash("cd34")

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

        def resolved(domains):
            return {
                n: (
                    {**f, "source": str(Path(f["source"].rpartition(":")[0]).resolve())}
                    if f.get("kind") != "external"
                    else f
                )
                for n, f in domains.value.items()
            }

        self.assertEqual(resolved(again.domains), resolved(pedigree.domains))
        saved = (pp / st.VERSIONS).read_text()
        self.assertIn('"source":"pkg/core.py:', saved)  # relative to .pp's folder
        self.assertEqual(observe(again, self.scanned()), [])
        self.assertEqual(st.read_digests(pp), pedigrees(pedigree))
        self.assertEqual(st.load(self.root / "none").nodes, {})

    def test_events_are_appended_and_tags_are_booleans(self):
        pp = self.root / ".pp"
        st.add_event(pp, AB12, st.Event("Tested.Unit", time=1))
        st.add_event(pp, [AB12, CD34], st.Event("Dev.Good", time=2))
        self.assertEqual(st.current_tags(pp, AB12), {"Tested.Unit", "Dev.Good"})
        st.add_event(pp, AB12, st.Event("Dev.Good", False, time=3))
        self.assertEqual(st.current_tags(pp, AB12), {"Tested.Unit"})
        self.assertEqual(len(st.read_events(pp, AB12)), 3)
        self.assertEqual(len(st.event_path(pp, AB12).read_text().splitlines()), 3)
        self.assertEqual(st.current_tags(pp, CD34), {"Dev.Good"})
        with self.assertRaises(st.StoreError):
            st.add_event(pp, AB12, st.Event("not a tag"))

    def test_find(self):
        (self.root / ".git").mkdir()
        inner = self.root / "pkg"
        self.assertEqual(st.find_store(inner), (self.root / ".pp").resolve())
        (inner / ".pp").mkdir()
        self.assertEqual(st.find_store(inner), (inner / ".pp").resolve())
        custom = {"PEDIGREE_PP": str(self.root / "elsewhere")}
        self.assertEqual(
            st.choose_store(custom, inner), (self.root / "elsewhere").resolve()
        )
        self.assertEqual(st.choose_store({}, inner), (inner / ".pp").resolve())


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
        status = self.run_main("status", "--pp", pp)[1]
        self.assertIn("Tested.Unit: 4 of", status)
        self.assertIn("Dev.Good: 4 of", status)
        self.assertIn("(a folder)", status)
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


def run_quiet(*args, cwd):
    import subprocess

    return subprocess.run(args, cwd=cwd, capture_output=True, check=True, text=True)


class TreeTests(Fixture):
    def test_a_git_revision_scans_like_its_checkout(self):
        from conflux.pedigree.python_files import (
            read_python_files,
            read_python_files_at,
        )

        try:
            run_quiet("git", "init", "-q", cwd=self.root)
        except (OSError, Exception):
            self.skipTest("no git")
        run_quiet("git", "add", "-A", cwd=self.root)
        run_quiet(
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "c",
            cwd=self.root,
        )
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")  # after the commit
        at_commit = empty()
        observe(
            at_commit,
            scan_python_files(read_python_files_at("HEAD", ["pkg"], self.root)),
        )
        now = empty()
        observe(now, scan_python_files(read_python_files(self.root / "pkg")))
        self.assertEqual(set(at_commit.nodes), set(now.nodes))
        self.assertNotEqual(
            at_commit.nodes["pkg.core.helper"].digest,
            now.nodes["pkg.core.helper"].digest,
        )
        self.assertEqual(
            at_commit.nodes["pkg.base.Base"].digest, now.nodes["pkg.base.Base"].digest
        )

    def test_a_cit_revision_is_read_from_objects(self):
        from conflux.pedigree.python_files import read_python_files_at
        from conflux.vcs import commands as cmd
        from conflux.vcs.repo import init_repo

        repo = init_repo(self.root)
        cmd.add(repo, ["."])
        cmd.commit(repo, "c", author="t", time=1)
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")
        files = read_python_files_at("HEAD", ["pkg"], self.root)
        self.assertIn("x + LIMIT", files.texts[Path("pkg/core.py")])
        self.assertEqual(files.module_of(Path("pkg/core.py")), "pkg.core")
        self.assertEqual(files.module_of(Path("pkg/__init__.py")), "pkg")


class DiffAndWorkbookTests(Fixture):
    def run_main(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["-C", str(self.root), *map(str, args)])
        return code, out.getvalue()

    def commit(self):
        from conflux.vcs import commands as cmd
        from conflux.vcs.repo import init_repo, is_repo_dir, open_repo

        repo = open_repo(self.root) if is_repo_dir(self.root) else init_repo(self.root)
        cmd.add(repo, ["pkg"])
        return cmd.commit(repo, "c", author="t", time=1)

    def test_diff(self):
        self.commit()
        self.assertEqual(self.run_main("diff", "HEAD")[1], "unchanged\n")
        self.edit("pkg/core.py", "x + LIMIT", "x - LIMIT")
        out = self.run_main("diff", "HEAD", "pkg")[1]
        self.assertIn("pkg.core.helper  (code)", out)
        self.commit()
        self.assertEqual(self.run_main("diff", "HEAD~1", "HEAD")[1], out)
        self.assertEqual(self.run_main("diff", "nope")[0], 1)

    def test_workbook_round_trip(self):
        pp = self.root / ".pp"
        self.run_main("record", "pkg", "--pp", pp)
        self.run_main("tag", "Tested.Unit", "pkg.core.helper", "--pp", pp)
        book = self.root / "quality.csv"
        self.run_main("workbook", "pkg.core", "--out", book, "--pp", pp)
        rows = wb.read(book.read_text())
        self.assertEqual(rows[0].name, "pkg.core")
        helper = next(r for r in rows if r.name == "pkg.core.helper")
        self.assertEqual(helper.tags, {"Dev.Good": None, "Tested.Unit": True})
        # Unedited, nothing changes.
        self.assertEqual(
            self.run_main("ingest", book, "--pp", pp)[1].splitlines()[-1],
            f"ingested: 0 events from {book}",
        )
        # Edit: set Dev.Good on helper, clear Tested.Unit, add a new tag.
        text = book.read_text().splitlines()
        text[0] += ",Review.Done"
        for i, line in enumerate(text[1:], 1):
            if line.startswith("pkg.core.helper,"):
                cells = line.split(",")
                cells[4], cells[5], cells[6] = "looked at it", "1", "0"
                text[i] = ",".join(cells) + ",yes"
            else:
                text[i] = line + ","
        book.write_text("\n".join(text) + "\n")
        out = self.run_main("ingest", book, "--check", "--pp", pp)[1]
        self.assertIn("tag Dev.Good  pkg.core.helper", out)
        self.assertIn("untag Tested.Unit  pkg.core.helper", out)
        self.assertIn("tag Review.Done  pkg.core.helper", out)
        self.assertEqual(
            st.current_tags(pp, helper.pedigree), {"Tested.Unit"}
        )  # --check
        self.run_main("ingest", book, "--pp", pp)
        self.assertEqual(
            st.current_tags(pp, helper.pedigree), {"Dev.Good", "Review.Done"}
        )
        self.assertEqual(st.read_events(pp, helper.pedigree)[-1].note, "looked at it")
        self.assertIn(
            "ingested: 0 events", self.run_main("ingest", book, "--pp", pp)[1]
        )

    def test_a_bad_workbook_is_refused(self):
        book = self.root / "bad.csv"
        book.write_text("name,pedigree,Dev.Good\npkg.x,abc,1\n")
        with self.assertRaises(st.StoreError):
            wb.read(book.read_text())
        good = "a" * 64
        book.write_text(f"name,pedigree,not a tag\npkg.x,{good},1\n")
        with self.assertRaises(st.StoreError):
            wb.read(book.read_text())
        book.write_text(f"name,pedigree,Dev.Good\npkg.x,{good},maybe\n")
        with self.assertRaises(st.StoreError):
            wb.read(book.read_text())


class PytestPluginTests(Fixture):
    def run_pytest(self, *args):
        import os
        import subprocess
        import sys

        env = {
            **os.environ,
            "PYTHONPATH": python_path(),
            "PEDIGREE_PP": str(self.root / ".pp"),
            "PYTHONDONTWRITEBYTECODE": "1",  # edits within a second must show
        }
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "conflux.pedigree.pytest_plugin",
                "--pedigree",
                "-p",
                "no:cacheprovider",
                *args,
            ],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_each_test_tags_what_it_reaches(self):
        self.write("pytest.ini", "[pytest]\npedigree_paths = pkg tests\n")
        self.write(
            "tests/test_pkg.py",
            """
            from pkg.core import far, alone
            from pkg.base import Base

            def test_far():
                assert far(1) == 8

            def test_alone_fails():
                assert alone() == "wrong"

            class TestBase:
                def test_shared(self):
                    assert Base().shared() == 2
        """,
        )
        done = self.run_pytest()
        self.assertIn("1 failed, 2 passed", done.stdout)
        self.assertIn("Tested.Unit: set on", done.stdout)
        pp = self.root / ".pp"
        digests = st.read_digests(pp)
        tagged = {
            n for n, d in digests.items() if "Tested.Unit" in st.current_tags(pp, d)
        }
        self.assertTrue(
            {
                "test_pkg.test_far",
                "pkg.core.far",
                "pkg.core.user",
                "pkg.core.helper",
                "test_pkg.TestBase.test_shared",
                "pkg.base.Base.shared",
            }
            <= tagged,
            tagged,
        )
        self.assertNotIn("pkg.core.alone", tagged)  # its test failed
        cleared = st.latest_tag_values(st.read_events(pp, digests["pkg.core.alone"]))
        self.assertEqual(cleared, {"Tested.Unit": False})
        self.assertNotIn("pkg.core.odd", tagged)  # nothing reaches it
        # Fix it: a -k run tags only what it ran.
        self.edit("tests/test_pkg.py", '== "wrong"', "!= 'wrong'")
        done = self.run_pytest("-k", "alone")
        self.assertIn("1 passed", done.stdout)
        digests = st.read_digests(pp)
        self.assertIn("Tested.Unit", st.current_tags(pp, digests["pkg.core.alone"]))
