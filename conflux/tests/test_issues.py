"""The issue tracker: graph.py, tracker.py, and the issues plugin."""

import json
import unittest

from conflux.vcs import cli
from conflux.vcs import graph as g
from conflux.vcs import registry as reg
from conflux.vcs import tracker as tr
from conflux.vcs.complete import complete
from conflux.vcs.repo import open_repo
from test_vcs_cli import Sandbox


class GraphTests(unittest.TestCase):
    EDGES = (
        g.Edge("a", "depends", "b"),
        g.Edge("b", "depends", "c"),
        g.Edge("a", "depends", "d"),
        g.Edge("x", "parent", "a"),
    )

    def test_walk_and_reverse(self):
        self.assertEqual(
            list(g.walk(self.EDGES, "a", "depends")), [("b", 1), ("c", 2), ("d", 1)]
        )
        self.assertEqual(
            g.reachable(self.EDGES, "c", "depends", reverse=True), ["b", "a"]
        )
        self.assertEqual(g.reachable(self.EDGES, "a", "parent", reverse=True), ["x"])

    def test_cycles(self):
        self.assertEqual(
            g.cycle_if_added(self.EDGES, g.Edge("c", "depends", "a")),
            ["c", "a", "b", "c"],
        )
        self.assertIsNone(g.cycle_if_added(self.EDGES, g.Edge("c", "parent", "a")))
        looped = self.EDGES + (g.Edge("c", "depends", "a"),)
        self.assertEqual(g.cycles(looped, "depends"), [["a", "b", "c"]])
        self.assertEqual(g.cycles(self.EDGES, "depends"), [])

    def test_order_ready_and_waiting(self):
        self.assertEqual(
            g.order(["a", "b", "c", "d"], self.EDGES, "depends"), ["c", "b", "d", "a"]
        )
        done = {"c"}.__contains__
        self.assertEqual(g.ready("abcd", self.EDGES, "depends", done), ["b", "d"])
        self.assertEqual(g.waiting_on(self.EDGES, "a", "depends", done), ["b", "d"])


class ItemFileTests(unittest.TestCase):
    RELS = list(tr.DEFAULTS["links"])

    def test_round_trip(self):
        item = tr.Item(
            "i-1",
            {"title": "T", "kind": "issue", "status": "open", "priority": "high"},
            (("label", "bug"), ("depends", "i-2"), ("label", "ui")),
            "body\n\nmore",
        )
        text = tr.dump_item(item, self.RELS)
        self.assertEqual(
            text.splitlines()[:7],
            ["title: T", "kind: issue", "status: open", "priority: high",
             "depends: i-2", "label: bug", "label: ui"],
        )  # fmt: skip
        back = tr.parse_item("i-1", text, self.RELS)
        self.assertEqual(back.body.strip(), "body\n\nmore")
        self.assertEqual(set(back.links), set(item.links))
        self.assertEqual(back.fields, item.fields)

    def test_merge_leftovers(self):
        text = "title: A\nstatus: open\nstatus: closed\nlabel: x\nlabel: x\n\nbody\n"
        item = tr.parse_item("i-1", text, self.RELS)
        self.assertEqual(item.status, "closed")  # the last wins
        self.assertEqual(item.conflicts, ("status",))
        self.assertEqual(item.links, (("label", "x"),))


class TrackerTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "src/parser.py", "x\n")

    def cc(self, *args, ok=True, where=None):
        return self.run_cc(where or self.repo, *args, ok=ok)

    def new(self, *args, where=None):
        return self.cc(*args, where=where).strip()

    def items(self):
        return tr.load_items(tr.require_store(open_repo(self.root / self.repo)))

    def test_init_is_a_store_domain_outside_commits(self):
        out = self.cc("issue", "init")
        self.assertIn("declared the .ii store domain", out)
        self.assertIn('"kind":"store"', self.read("repo/domains.jsonl"))
        self.assertIn("issues=(kept apart from commits)", self.cc("config"))
        self.new("issue", "new", "One")
        status = self.cc("status")
        self.assertNotIn(".ii", status)
        self.assertIn("domains.jsonl", status)  # yours to commit
        self.assertIn("there's a tracker already", self.cc("issue", "init", ok=False))
        self.assertIn("new i-", self.cc("-C", ".ii", "log", "--oneline"))
        self.assertIn(
            "no issue tracker", self.run_cc(self.init("bare"), "issue", ok=False)
        )

    def test_requirements_issues_and_hierarchy(self):
        self.cc("issue", "init")
        r1 = self.new("req", "new", "Inputs are validated")
        r2 = self.new("req", "new", "Empty input is rejected", "--parent", r1)
        i1 = self.new("issue", "new", "Parser crashes", "--parent", r2[:4])
        alone = self.new("issue", "new", "Standalone")
        self.assertTrue(r1.startswith("r-") and i1.startswith("i-"))
        tree = self.cc("issue", "list", "--tree").splitlines()
        self.assertEqual([line.split()[0] for line in tree], [alone, r1, r2, i1])
        self.assertTrue(tree[3].startswith(f"    {i1}"))  # under r2, under r1
        self.assertIn("(0/2 done)", tree[1])
        self.assertNotIn(alone, self.cc("req", "list"))
        err = self.cc("issue", "link", r1, "parent", i1, ok=False)
        self.assertIn("a requirement's parent is a requirement, not an issue", err)
        self.cc("issue", "close", i1)
        self.assertIn("(1/2 done)", self.cc("req", "list"))
        self.assertNotIn(i1, self.cc("issue", "list"))
        self.assertIn(i1, self.cc("issue", "list", "--all"))
        self.cc("issue", "reopen", i1)
        self.assertIn("open", self.cc("issue", "show", i1))

    def test_dependencies(self):
        self.cc("issue", "init")
        base = self.new("issue", "new", "Tokenizer")
        top = self.new("issue", "new", "Parser", "--depends", base)
        self.assertIn(f"(waits on {base})", self.cc("issue", "list", "--blocked"))
        self.assertNotIn(top, self.cc("issue", "list", "--ready"))
        err = self.cc("issue", "link", base, "depends", top, ok=False)
        self.assertIn(f"makes a cycle: {base} -> {top} -> {base}", err)
        deps = self.cc("issue", "deps", top)
        self.assertIn(f"[ ] {base}  Tokenizer (open)", deps)
        self.cc("issue", "close", base)
        self.assertIn(top, self.cc("issue", "list", "--ready"))
        self.assertIn(f"blocks:   {top}", self.cc("issue", "show", base))
        self.assertIn("still linked", self.cc("issue", "rm", base, ok=False))
        self.cc("issue", "unlink", top, "depends", base)
        self.cc("issue", "rm", base)
        self.assertNotIn(base, self.cc("issue", "list", "--all"))
        self.assertEqual(self.cc("issue", "check"), "ok: 1 item(s)\n")

    def test_configuration_and_templates(self):
        self.cc("issue", "init")
        config = {
            "kinds": {
                "epic": {"prefix": "e", "statuses": ["idea", "doing", "shipped"]},
                "issue": {"statuses": ["open", "review", "closed"]},
            },
            "fields": {"priority": {"choices": ["low", "high"], "default": "low"}},
        }
        self.write("repo/.ii/tracker.json", json.dumps(config))
        self.write(
            "repo/.ii/templates/chore.md",
            "label: chore\npriority: high\n\nFor {author} on {date}.\n",
        )
        epic = self.new("issue", "new", "Big thing", "--kind", "epic")
        self.assertTrue(epic.startswith("e-"))
        chore = self.new("issue", "new", "Tidy", "--template", "chore")
        shown = self.cc("issue", "show", chore)
        self.assertIn("priority: high", shown)
        self.assertIn("For tester on 2023-", shown)
        self.assertIn("labels:   chore", shown)
        self.cc("issue", "set", chore, "status=review")
        err = self.cc("issue", "set", chore, "priority=urgent", ok=False)
        self.assertIn("priority is one of: low, high", err)
        self.assertIn(
            "status is one of: idea, doing, shipped",
            self.cc("issue", "set", epic, "status=open", ok=False),
        )
        self.assertIn('"epic"', self.cc("issue", "config"))
        self.assertIn("chore", self.cc("issue", "templates"))

    def test_paths_branches_and_commits(self):
        self.cc("issue", "init")
        item = self.new("issue", "new", "Parser crashes on empty input")
        self.run_cc(f"{self.repo}/src", "issue", "link", item, "ref", "path:parser.py")
        self.assertIn("ref:      path:src/parser.py", self.cc("issue", "show", item))
        self.assertIn(item, self.run_cc(f"{self.repo}/src", "issue", "list", "."))
        self.assertIn(item, self.cc("issue", "list", "src"))
        self.cc("issue", "new", "Elsewhere")
        self.assertNotIn("Elsewhere", self.cc("issue", "list", "src"))
        out = self.cc("issue", "start", item)
        branch = f"{item}-parser-crashes-on-empty-input"
        self.assertIn(f"on branch {branch}; {item} is active", out)
        self.assertIn(f"* {branch}", self.cc("branch"))
        self.write("repo/src/parser.py", "y\n")
        self.cc("commit", "-a", "-m", "guard empty input", "--issue", item[:5])
        self.assertIn(f"Issue: {item}", self.cc("log", "-n", "1"))
        shown = self.cc("issue", "show", item)
        self.assertIn(f"branches: {branch}", shown)
        self.assertRegex(shown, r"commits:  [0-9a-f]{8} guard empty input")
        self.cc("issue", "link", item, "ref", "commit:HEAD")
        self.assertIn(f"commit:{self.head(self.repo)}", self.cc("issue", "show", item))

    def test_start_is_journaled_and_undone_the_rest_is_not(self):
        self.cc("issue", "init")
        item = self.new("issue", "new", "Fix")
        self.cc("issue", "start", item)
        self.assertIn("issue new", self.cc("journal"))
        # Undo skips the `issue` commands that only read the project (new,
        # list, ...) and takes back the start: back on main, branch gone.
        self.assertIn(f"Undid", self.cc("undo"))
        self.assertEqual(self.cc("branch"), "* main\n")
        self.assertIn(item, self.cc("issue", "list"))  # .ii keeps its history

    def test_export_and_import(self):
        self.cc("issue", "init")
        req = self.new("req", "new", "Validated")
        issue = self.new("issue", "new", "Crash", "--parent", req, "--label", "bug")
        exported = self.cc("issue", "export")
        self.write("repo/out.json", exported)
        self.assertEqual(len(json.loads(exported)["items"]), 2)
        other = self.init("other")
        self.run_cc(other, "issue", "init")
        self.write("other/ok.json", exported)
        self.assertIn(
            "imported 2 item(s)", self.run_cc(other, "issue", "import", "ok.json")
        )
        self.assertIn(f"parent:   {req}", self.run_cc(other, "issue", "show", issue))
        again = self.run_cc(other, "issue", "import", "ok.json")
        self.assertIn("imported 0 item(s), 2 already here", again)
        # A hand-written list; an id that's taken by another item is remapped.
        mine = [
            {"id": req, "title": "Something else", "kind": "requirement"},
            {"title": "Child", "links": {"parent": [req], "label": "new"}},
        ]
        self.write("other/mine.json", json.dumps(mine))
        out = self.run_cc(other, "issue", "import", "mine.json")
        self.assertIn(f"{req} is now r-", out)
        renamed = out.split("is now ")[1].split()[0]
        child = [
            i for i in self.run_cc(other, "issue", "list").splitlines() if "Child" in i
        ][0]
        self.assertIn(
            f"parent:   {renamed}",
            self.run_cc(other, "issue", "show", child.split()[0]),
        )
        self.assertIn(
            "not an issues export",
            self.run_cc(other, "issue", "import", "../repo/src/parser.py", ok=False),
        )

    def test_trackers_merge_like_any_repository(self):
        self.cc("issue", "init")
        item = self.new("issue", "new", "Shared")
        self.run_cc("", "clone", "repo/.ii", "theirs")
        self.cc("issue", "link", item, "label", "ours")
        self.cc("issue", "set", item, "title=Our title")
        rels = list(tr.DEFAULTS["links"])
        theirs = tr.parse_item(item, self.read(f"theirs/items/{item}.md"), rels)
        theirs = tr.Item(
            item,
            {**theirs.fields, "title": "Their title"},
            theirs.links + (("label", "theirs"),),
        )
        self.write(f"theirs/items/{item}.md", tr.dump_item(theirs, rels))
        self.run_cc("theirs", "commit", "-a", "-m", "their edit")
        self.run_cc(f"{self.repo}/.ii", "remote", "add", "t", str(self.root / "theirs"))
        self.run_cc(f"{self.repo}/.ii", "pull", "t")
        merged = self.items()[item]
        self.assertEqual(set(merged.linked("label")), {"ours", "theirs"})
        self.assertIn("title was set twice", self.cc("issue", "check", ok=False))
        self.cc("issue", "set", item, "title=Agreed")
        self.assertIn("ok", self.cc("issue", "check"))

    def test_a_clone_gets_the_tracker_from_the_domain_source(self):
        self.cc("issue", "init")
        self.new("issue", "new", "Shared work")
        self.cc("domain", "rm", "issues")
        self.cc(
            "domain",
            "add",
            "issues",
            "store",
            "--path",
            ".ii",
            "--source",
            "../repo/.ii",
        )
        self.cc("add", "domains.jsonl")
        self.cc("commit", "-m", "declare the tracker")
        self.run_cc("", "clone", "repo", "copy")
        out = self.run_cc("copy", "issue", "init")
        self.assertIn("cloned from ../repo/.ii", out)
        self.assertIn("Shared work", self.run_cc("copy", "issue", "list"))

    def test_completion(self):
        self.cc("issue", "init")
        item = self.new("issue", "new", "Open one")
        done = self.new("issue", "new", "Done one")
        self.cc("issue", "close", done)
        cwd = self.root / self.repo

        def words(*typed):
            registry = reg.load(open_repo(cwd), cli.CORE)
            return complete(registry, list(typed), cwd, cli.find_repo)

        self.assertEqual(words("commit", "--issue", ""), [item])
        self.assertEqual(words("issue", "show", ""), sorted([item, done]))
        self.assertEqual(words("issue", "link", item, "dep"), ["depends"])
        self.assertIn("branch:main", words("issue", "link", item, "ref", ""))
        self.assertEqual(words("issue", "link", item, "ref", "path:s"), ["path:src/"])
        self.assertEqual(words("issue", "set", item, "status=c"), ["status=closed"])
        self.assertEqual(words("req", "list", "--kind", "r"), ["requirement"])
