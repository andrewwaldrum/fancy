"""The issue tracker: tracker.py, the issues plugin, and ii."""

import io
import os
import subprocess
import sys
import unittest
from pathlib import Path

from ff.host.complete import complete
from ff.repo import open_repo
from ff.testing import Sandbox, python_path

import fancy_data_store
import fancy_types
import ff
import ii
from ff import cli
from ff.host import registry as reg
from ff import commands as cmd
from ff import serve as srv
from ff.plugins import serve as serve_plugin
from ii import cli as ii_cli
from ii import tracker as tr


class ItemFileTests(unittest.TestCase):
    LINKS = tr.DEFAULTS["links"]
    TEXT = "title: T\nstatus: open\nlabel: bug\nlabel: ui\n\nbody\n\nmore\n"

    def test_read(self):
        item = tr.parse_item(Path("i-1.md"), self.TEXT, self.LINKS)
        self.assertEqual((item.id, item.title, item.status), ("i-1", "T", "open"))
        self.assertEqual(item.linked("label"), ["bug", "ui"])
        self.assertEqual(item.body, "body\n\nmore\n")

    def test_edit_a_line_in_place(self):
        text = tr.with_field(self.TEXT, "status", "closed")
        self.assertEqual(text, self.TEXT.replace("open", "closed"))
        self.assertEqual(tr.with_link(text, "label", "ui"), text)
        self.assertIn(
            "label: ui\ndepends: i-2\n\nbody", tr.with_link(text, "depends", "i-2")
        )

    def test_a_merge_that_set_a_field_twice(self):
        both = "title: A\nstatus: open\nstatus: closed\n"
        item = tr.parse_item(Path("i-1.md"), both, self.LINKS)
        self.assertEqual((item.status, item.conflicts), ("closed", ("status",)))
        self.assertEqual(
            tr.with_field(both, "status", "open"), "title: A\nstatus: open\n"
        )


class TrackerSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "src/parser.py", "x\n")

    def ii(self, *args, ok=True, where=None):
        return self.run_ff(where or self.repo, "issues", *args, ok=ok)

    def new(self, *args):
        """Makes an item; returns its id (the file's name)."""
        return Path(self.ii("new", *args).strip()).stem

    def item_file(self, item_id, repo=None):
        return f"{repo or self.repo}/.ii/items/{item_id}.md"

    def add_lines(self, item_id, *lines):
        """Edits an item's header, the way you would in an editor."""
        head, _, body = self.read(self.item_file(item_id)).partition("\n\n")
        self.write(self.item_file(item_id), "\n".join([head, *lines]) + "\n\n" + body)


class TrackerTests(TrackerSandbox):
    def test_init_is_a_store_domain_outside_commits(self):
        self.assertIn(".ii  issue tracker started; declared", self.ii("init"))
        self.assertIn(
            "issues=(kept apart from commits)", self.run_ff(self.repo, "config")
        )
        self.new("One")
        status = self.run_ff(self.repo, "status")
        self.assertNotIn(".ii", status)
        self.assertIn("domains.jsonl", status)  # yours to commit
        self.assertIn("there's a tracker already", self.ii("init", ok=False))
        self.assertIn(
            "no issue tracker", self.run_ff(self.init("x"), "issues", ok=False)
        )

    def test_new_prints_the_file_to_edit(self):
        self.ii("init")
        out = self.ii("new", "Parser", "crashes")
        self.assertRegex(out, r"^\.ii/items/i-[0-9a-f]{6}\.md\n$")
        text = self.read(f"{self.repo}/{out.strip()}")
        self.assertTrue(
            text.startswith("title: Parser crashes\nkind: issue\nstatus: open\n")
        )
        self.assertIn("author: tester", text)
        req = self.ii("new", "-t", "requirement", "Validated").strip()
        self.assertIn("/r-", req)
        self.assertIn("## Done when", self.read(f"{self.repo}/{req}"))
        here = self.run_ff(f"{self.repo}/src", "issues", "new", "From", "here")
        self.assertTrue(here.startswith("../.ii/items/i-"))  # relative to you
        self.assertIn("no template 'nope'", self.ii("new", "-t", "nope", "x", ok=False))

    def test_edits_to_the_files_are_committed(self):
        self.ii("init")
        item = self.new("Typo")
        self.add_lines(item, "label: docs")
        self.ii("list")
        self.assertIn(f"edit {item}", self.ii("log", "--oneline"))
        self.assertEqual(self.run_ff(f"{self.repo}/.ii", "status", "-s"), "")

    def test_list_show_close_and_dependencies(self):
        self.ii("init")
        req = self.new("-t", "requirement", "Validated")
        base = self.new("Tokenizer")
        top = self.new("Parser")
        self.add_lines(
            top, f"parent: {req}", f"depends: {base}", "ref: path:src/parser.py"
        )
        listed = self.ii()
        self.assertIn(f".ii/items/{top}.md  open     Parser  (waits on {base})", listed)
        self.assertIn(f".ii/items/{req}.md  draft    Validated", listed)
        shown = self.ii("show", top[:4])
        self.assertTrue(shown.startswith(f".ii/items/{top}.md\n\ntitle: Parser"))
        self.assertIn(f"waits on:\n  .ii/items/{base}.md  open", shown)
        self.assertIn(f"children:\n  .ii/items/{top}.md", self.ii("show", req))
        self.assertIn(f"blocks:\n  .ii/items/{top}.md", self.ii("show", base))
        self.assertIn(top, self.run_ff(f"{self.repo}/src", "issues", "list", "."))
        self.assertNotIn(f"{base}.md", self.ii("list", "src"))
        self.assertIn(f"{base}.md  closed", self.ii("close", base))
        self.assertNotIn("waits on", self.ii())
        self.assertNotIn(base, self.ii())
        self.assertIn(base, self.ii("list", "-a"))
        self.assertIn("ambiguous item", self.ii("show", "i-", ok=False))

    def test_start_and_commits(self):
        self.ii("init")
        item = self.new("Parser crashes on empty input")
        out = self.ii("start", item)
        branch = f"{item}-parser-crashes-on-empty-input"
        self.assertTrue(out.startswith(f"on branch {branch}\n"))
        self.assertIn("active", out)
        self.assertIn(f"* {branch}", self.run_ff(self.repo, "branch"))
        self.write(f"{self.repo}/src/parser.py", "y\n")
        self.run_ff(self.repo, "commit", "-a", "-m", "guard", "--issue", item)
        self.assertIn(f"Issue: {item}", self.run_ff(self.repo, "log", "-n", "1"))
        shown = self.ii("show", item)
        self.assertIn(f"ref: branch:{branch}", shown)
        self.assertIn(f"branches:\n  {branch}", shown)
        self.assertRegex(shown, r"commits:\n  [0-9a-f]{8} guard")

    def test_undo_takes_back_start_and_skips_the_rest(self):
        self.ii("init")
        item = self.new("Fix")
        self.ii("start", item)
        self.ii("list")
        self.assertIn("Undid", self.run_ff(self.repo, "undo"))
        self.assertEqual(self.run_ff(self.repo, "branch"), "* main\n")
        self.assertIn(item, self.ii())  # .ii keeps its own history

    def test_check(self):
        self.ii("init")
        a, b = self.new("A"), self.new("B")
        self.add_lines(a, f"depends: {b}", "parent: i-gone")
        self.add_lines(b, f"depends: {a}")
        err = self.ii("check", ok=False)
        self.assertIn(f"{a}: parent i-gone doesn't exist", err)
        self.assertIn(f"cycle: {a} -> {b} -> {a}", err)

    def test_other_words_are_ff_commands_in_ii(self):
        self.ii("init")
        self.new("One")
        self.assertIn("new i-", self.ii("log", "--oneline"))
        self.assertIn("(that ran in .ii)", self.ii("checkout", "nope", ok=False))

    def test_export_and_import(self):
        self.ii("init")
        req = self.new("-t", "requirement", "Validated")
        child = self.new("Crash")
        self.add_lines(child, f"parent: {req}")
        self.write("out.json", self.ii("export"))
        other = self.init("other")
        self.run_ff(other, "issues", "init")
        clash = Path(self.run_ff(other, "issues", "new", "Mine").strip()).stem
        self.write(
            f"{other}/.ii/items/{req}.md", self.read(self.item_file(clash, other))
        )
        self.run_ff(other, "issues", "list")  # commits that edit: req's id is taken
        out = self.run_ff(other, "issues", "import", "../out.json")
        renamed = [line for line in out.splitlines() if f"(was {req})" in line][0]
        new_req = Path(renamed.split()[0]).stem
        self.assertIn(f"parent: {new_req}", self.read(self.item_file(child, other)))
        self.assertIn(f"was: {req}", self.read(self.item_file(new_req, other)))
        again = self.run_ff(other, "issues", "import", "../out.json")
        lines = {f"already here: {req}", f"already here: {child}"}
        self.assertEqual(set(again.splitlines()), lines)
        self.assertIn(
            "not an issues export", self.ii("import", "src/parser.py", ok=False)
        )

    def test_trackers_merge_like_any_repository(self):
        self.ii("init")
        item = self.new("Shared")
        self.run_ff("", "clone", f"{self.repo}/.ii", "theirs")
        self.add_lines(item, "label: ours")
        self.ii("list")
        text = self.read(f"theirs/items/{item}.md")
        self.write(f"theirs/items/{item}.md", tr.with_link(text, "label", "theirs"))
        self.run_ff("theirs", "commit", "-a", "-m", "their label")
        self.ii("remote", "add", "t", str(self.root / "theirs"))
        self.ii("pull", "t")
        merged = self.read(self.item_file(item))
        self.assertIn("label: ours\n", merged)
        self.assertIn("label: theirs\n", merged)
        self.assertIn("ok", self.ii("check"))

    def test_a_clone_gets_the_tracker_from_the_domain_source(self):
        self.ii("init")
        self.new("Shared work")
        self.run_ff(self.repo, "domain", "rm", "issues")
        self.run_ff(
            self.repo, "domain", "add", "issues", "store",
            "--path", ".ii", "--source", "../repo/.ii",
        )  # fmt: skip
        self.run_ff(self.repo, "add", "domains.jsonl")
        self.run_ff(self.repo, "commit", "-m", "declare the tracker")
        self.run_ff("", "clone", "repo", "copy")
        self.assertIn("cloned from ../repo/.ii", self.run_ff("copy", "issues", "init"))
        self.assertIn("Shared work", self.run_ff("copy", "issues"))

    def test_completion(self):
        self.ii("init")
        item, done = self.new("Open one"), self.new("Done one")
        self.ii("close", done)
        cwd = self.root / self.repo

        def words(*typed):
            registry = reg.load(cli.FF, open_repo(cwd))
            return complete(cli.FF, registry, list(typed), cwd)

        self.assertEqual(words("commit", "--issue", ""), [item])
        self.assertEqual(words("issues", "show", ""), sorted([item, done]))
        self.assertEqual(words("issues", "close", ""), [item])
        self.assertEqual(words("issues", "new", "-t", "b"), ["bug"])
        self.assertIn("start", words("issues", ""))


class StandaloneTests(TrackerSandbox):
    def test_ii_words_are_ff_issues_words(self):
        self.assertEqual(ii_cli.as_ff(["new", "x"]), ["issues", "new", "x"])
        self.assertEqual(ii_cli.as_ff(["-C", "d", "list"]), ["-C", "d", "issues", "list"])
        self.assertEqual(ii_cli.as_ff([]), ["issues"])
        done = ["__complete", "--", "issues", "sh"]
        self.assertEqual(ii_cli.as_ff(["__complete", "--", "sh"]), done)
        dirs = ["__complete", "--", "-C", "s"]
        self.assertEqual(ii_cli.as_ff(dirs), dirs)  # completing -C's directory

    def test_ii_runs_on_its_own(self):
        self.ii("init")
        env = {**os.environ, "PYTHONPATH": python_path(ii, ff, fancy_data_store, fancy_types)}

        def run(*argv):
            done = subprocess.run(
                [sys.executable, "-m", "ii.cli", *argv],
                cwd=self.root / self.repo, capture_output=True, text=True, env=env,
            )  # fmt: skip
            return done.stdout

        path = run("new", "From", "ii").strip()
        self.assertTrue(path.startswith(".ii/items/i-"))
        self.assertIn("From ii", run())
        self.assertEqual(run("__complete", "--", "sho"), "show\n")


class ServeTests(TrackerSandbox):
    def test_serve_saves_and_syncs_the_tracker_too(self):
        self.ii("init")
        item = self.new("Shared")
        self.run_ff("", "clone", f"{self.repo}/.ii", "hub", "--bare")
        self.ii("remote", "add", "hub", str(self.root / "hub"))
        self.add_lines(item, "label: served")  # an edit for serve to save
        project = open_repo(self.root / self.repo)
        options = srv.ServeOptions(interval=0.01, settle=0, sync_every=0)
        stores = [serve_plugin.store_target(options)(r) for r in cmd.stores(project)]
        self.assertEqual([t.options.remotes for t in stores], [("hub",)])
        out = io.StringIO()
        srv.serve(
            [serve_plugin.target(project, options), *stores],
            stdin=io.StringIO("quit\n"),
            out=out,
        )
        self.assertIn(f"[.ii] ", out.getvalue())
        self.assertIn(f"save items/{item}.md", self.ii("log", "--oneline"))
        self.run_ff("", "clone", "hub", "check")
        self.assertIn("label: served", self.read(f"check/items/{item}.md"))
