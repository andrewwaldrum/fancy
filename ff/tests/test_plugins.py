"""Plugins: loading from each scope, journaling, and shell completion."""

import json
import os
import subprocess
import sys
import textwrap
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from ff.complete import complete
from ff.repo import open_repo, read_config, write_config
from ff.testing import Sandbox, python_path

import fancy_data_store
import fancy_types
import ff
import ii
from ff import cli
from ff import registry as reg

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "plugins"

HELLO = """
from ff.plugin import Command

def run(ctx):
    return f"hello {ctx.args.who} from {SCOPE}"

COMMANDS = [Command("hello", "say hello", run,
                    lambda p: p.add_argument("who", nargs="?", default="you"),
                    effect="reads",
                    complete={"who": lambda c: ["world", "wide"]})]
"""


class PluginTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()

    def ff(self, *args, ok=True):
        return self.run_ff(self.repo, *args, ok=ok)

    def plugin_file(self, name, scope="project", source=HELLO):
        text = f"SCOPE = {scope!r}\n" + textwrap.dedent(source)
        self.write(name, text)
        return self.root / name

    def project_plugins(self, *specs):
        repo = open_repo(self.root / self.repo)
        write_config(repo, {**read_config(repo), "plugins": list(specs)})

    def user_plugins(self, *specs):
        self.write("user-config.json", json.dumps({"plugins": list(specs)}))

    def test_builtin_commands_are_plugins(self):
        registry = reg.load(None, cli.CORE)
        self.assertEqual(registry.commands["commit"].scope, "builtin")
        self.assertEqual(registry.commands["undo"].scope, "builtin")
        self.assertEqual(registry.commands["init"].scope, "builtin")
        # Only plugin stays in the core, so plugins can always be fixed.
        core = [n for n, c in registry.commands.items() if c.scope == "core"]
        self.assertEqual(core, ["plugin"])
        self.assertEqual(registry.problems, ())
        listed = self.ff("plugin")
        self.assertRegex(listed, r"blame\s+builtin")

    def test_project_plugin_file(self):
        self.plugin_file("repo/tools/hello.py")
        self.project_plugins("tools/hello.py")
        self.assertEqual(self.ff("hello", "world"), "hello world from project\n")
        code, out = cli.run_captured(self.root / self.repo, ["hello", "-h"])
        self.assertIn("usage: ff hello [-h] [who]", out)
        # Project plugins are for this repository only.
        other = self.init("other")
        code, out = cli.run_captured(self.root / other, ["hello"])
        self.assertEqual(code, 2)
        self.assertIn("invalid choice: 'hello'", out)

    def test_user_plugin_folder_and_override(self):
        self.plugin_file("mine/hello.py", "user")
        self.plugin_file("mine/_private.py", "user", "raise SystemExit('skipped')")
        self.user_plugins("mine/")  # a path needs a "/" (or .py): else a module
        self.assertIn("from user", self.ff("hello"))
        self.init("other")
        self.assertIn("from user", self.run_ff("other", "hello"))
        # A project plugin replaces the user's.
        self.plugin_file("repo/hello.py")
        self.project_plugins("hello.py")
        self.assertIn("from project", self.ff("hello"))
        self.assertRegex(self.ff("plugin"), r"hello\s+project .*\(replaces user\)")

    def test_a_plugin_can_replace_a_builtin_but_not_the_core(self):
        source = HELLO.replace('"hello"', '"blame"') + textwrap.dedent("""
            COMMANDS.append(Command("plugin", "no", run))
            """)
        self.plugin_file("repo/p.py", source=source)
        self.project_plugins("p.py")
        out = self.ff("blame", "x")
        self.assertEqual(out, "hello x from project\n")
        # The core's plugin still runs, and says why the other wasn't taken.
        code, out = cli.run_captured(self.root / self.repo, ["plugin"])
        self.assertEqual(code, 0)
        self.assertRegex(out, r"plugin\s+core")
        self.assertIn("can't replace the core command 'plugin'", out)

    def test_broken_plugins_warn_and_the_rest_works(self):
        self.plugin_file("repo/bad.py", source="raise RuntimeError('boom')")
        self.plugin_file("repo/empty.py", source="x = 1")
        self.project_plugins("bad.py", "empty.py", "missing.py", "no_such_module")
        self.commit_file(self.repo, "a.txt", "a\n")
        # Problems are warnings: the command still succeeds.
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["-C", str(self.root / self.repo), "status", "-s"])
        self.assertEqual(code, 0)
        warnings = err.getvalue()
        for text in ["boom", "no COMMANDS", "missing.py", "no_such_module"]:
            self.assertIn(text, warnings)

    def test_plugin_add_and_rm(self):
        self.write("repo/sub/x", "")
        self.run_ff(f"{self.repo}/sub", "plugin", "add", str(EXAMPLES / "wip.py"))
        repo = open_repo(self.root / self.repo)
        [spec] = read_config(repo)["plugins"]
        self.assertTrue(Path(spec).is_absolute())  # outside the repository
        self.assertIn("already listed", self.ff("plugin", "add", spec, ok=False))
        self.plugin_file("repo/hello.py")
        self.ff("plugin", "add", "hello.py")
        self.assertEqual(read_config(repo)["plugins"][1], "hello.py")
        self.ff("plugin", "rm", "hello.py")
        self.assertNotIn("hello.py", read_config(repo)["plugins"])
        self.plugin_file("repo/bad.py", source="x = 1")
        self.assertIn("no COMMANDS", self.ff("plugin", "add", "bad.py", ok=False))
        self.ff("plugin", "add", "--user", str(EXAMPLES / "stats.py"))
        user = json.loads(self.read("user-config.json"))
        self.assertEqual(user["plugins"], [str(EXAMPLES / "stats.py")])
        self.assertIn("isn't listed", self.ff("plugin", "rm", "nope", ok=False))


class LazyLoadingTests(Sandbox):
    """Each run is a new process, so sys.modules shows what it imported."""

    COUNTING = """
from pathlib import Path
from ff.plugin import Command

with open(Path(__file__).with_name("imports.log"), "a") as log:
    log.write("x")

COMMANDS = [Command("hello", HELP, lambda ctx: "hi", effect="reads")]
"""

    def setUp(self):
        super().setUp()
        self.repo = self.init()

    def ff(self, *argv, show="", ok=True):
        """Runs ff in a new process; then prints the names in sys.modules
        that contain `show`."""
        code = (
            "import sys\n"
            "from ff import cli\n"
            "try:\n"
            f"    status = cli.main({['-C', str(self.root / self.repo), *argv]!r})\n"
            "except SystemExit as exit:  # -h\n"
            "    status = exit.code\n"
            f"print(sorted(m for m in sys.modules if {show!r} and {show!r} in m))\n"
            "sys.exit(status)"
        )
        done = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": python_path(ff, ii, fancy_data_store, fancy_types)},
        )
        self.assertEqual(done.returncode == 0, ok, done.stderr)
        return done.stdout + done.stderr

    def test_only_the_used_builtin_is_imported(self):
        self.ff("status")  # the first run fills the index
        out = self.ff("status", show="ff.plugins.")
        self.assertIn("['ff.plugins.basic']", out)
        self.assertIn("[]", self.ff("-h", show="ff.plugins."))
        self.assertIn("squash", self.ff("-h"))
        self.assertIn("--strategy", self.ff("squash", "-h"))

    def test_a_plugin_is_imported_when_used_or_changed(self):
        imports = self.root / "repo" / "tools" / "imports.log"
        count = lambda: len(imports.read_text()) if imports.exists() else 0
        self.write("repo/tools/hello.py", "HELP = 'say hi'\n" + self.COUNTING)
        repo = open_repo(self.root / self.repo)
        write_config(repo, {**read_config(repo), "plugins": ["tools/hello.py"]})
        self.ff("status")
        self.assertEqual(count(), 1)  # new: imported once for the index
        self.ff("status")
        self.assertIn("say hi", self.ff("-h"))
        self.assertEqual(count(), 1)  # from the index
        self.assertIn("hi", self.ff("hello"))
        self.assertEqual(count(), 2)  # used
        self.write("repo/tools/hello.py", "HELP = 'say hello'\n" + self.COUNTING)
        self.assertIn("say hello", self.ff("-h"))
        self.assertEqual(count(), 3)  # changed
        self.ff("plugin")
        self.assertEqual(count(), 4)  # ff plugin imports them all afresh
        # A plugin that breaks after it was indexed fails only its command.
        self.write("repo/tools/helper.py", "")
        self.write(
            "repo/tools/hello.py",
            "import sys, pathlib\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n"
            "import helper\nHELP = helper.HELP\n" + self.COUNTING,
        )
        self.write("repo/tools/helper.py", "HELP = 'ok'\n")
        self.ff("status")
        self.write("repo/tools/helper.py", "raise RuntimeError('broken helper')\n")
        self.ff("status")
        err = self.ff("hello", ok=False)
        self.assertIn("ff: project plugin", err)
        self.assertIn("broken helper", err)


class ExamplePluginTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        for name in ("wip", "todo", "stats"):
            self.run_ff(self.repo, "plugin", "add", str(EXAMPLES / f"{name}.py"))

    def test_wip_is_journaled_and_undone(self):
        self.commit_file(self.repo, "a.txt", "a\n")
        self.assertIn("nothing to save", self.run_ff(self.repo, "wip", ok=False))
        self.write("repo/b.txt", "b\n")
        self.assertIn("saved 1 file", self.run_ff(self.repo, "wip"))
        self.assertIn("wip: b.txt", self.run_ff(self.repo, "log", "--oneline"))
        self.assertIn("wip", self.run_ff(self.repo, "journal"))
        self.run_ff(self.repo, "undo")
        self.assertNotIn("wip:", self.run_ff(self.repo, "log", "--oneline"))
        self.assertEqual(self.read("repo/b.txt"), "b\n")  # the file stays

    def test_wip_replays_after_an_earlier_undo(self):
        self.commit_file(self.repo, "a.txt", "a\n")
        self.run_ff(self.repo, "branch", "x")
        self.write("repo/b.txt", "b\n")
        self.run_ff(self.repo, "wip", "-m", "later")
        number = [
            line.split()[0].rstrip("x")
            for line in self.run_ff(self.repo, "journal").splitlines()
            if line.endswith("branch x")
        ][0]
        out = self.run_ff(self.repo, "undo", number)
        self.assertIn("re-ran: wip -m later", out)
        self.assertIn("wip: later", self.run_ff(self.repo, "log", "--oneline"))
        self.assertNotIn("x", self.run_ff(self.repo, "branch"))

    def test_todo_and_stats(self):
        self.commit_file(self.repo, "src/a.py", "x = 1  # TODO: fix\ny = 2\n")
        self.commit_file(self.repo, "notes.md", "FIXME later\n")
        out = self.run_ff(self.repo, "todo")
        self.assertIn("src/a.py:1  tester", out)
        self.assertIn("notes.md:1", out)
        self.assertNotIn("notes", self.run_ff(self.repo, "todo", "src"))
        self.assertIn("no XXX lines", self.run_ff(self.repo, "todo", "--tag", "XXX"))
        stats = self.run_ff(self.repo, "stats").splitlines()
        self.assertEqual(stats[1].split(), ["tester", "2", "3"])
        # Read-only plugin commands never re-run on replay.
        self.assertIn("stats", self.run_ff(self.repo, "journal"))


class CompletionTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "src/app.py", "x\n")
        self.commit_file(self.repo, "notes.md", "n\n")
        self.run_ff(self.repo, "branch", "feature")
        self.run_ff(self.repo, "tag", "v1")
        self.run_ff(self.repo, "domain", "add", "numpy", "external", "--value", "1")
        self.cwd = self.root / self.repo

    def complete(self, *words, cwd=None):
        registry = reg.load(open_repo(self.cwd), cli.CORE)
        return complete(registry, list(words), cwd or self.cwd, cli.find_repo)

    def test_commands_and_global_options(self):
        self.assertEqual(self.complete("che"), ["checkout"])
        self.assertIn("squash", self.complete(""))
        self.assertEqual(
            self.complete("-"),
            ["-C", "-h", "--help", "--outmode=human", "--outmode=ff", "--outmode=json", "--outmode=script"],
        )
        self.assertEqual(self.complete("--outmode=s"), ["--outmode=script"])
        self.assertEqual(self.complete("--outmode=json", "che"), ["checkout"])

    def test_options(self):
        self.assertIn("--oneline", self.complete("log", "--"))
        self.assertEqual(self.complete("squash", "--str"), ["--strategy"])

    def test_values(self):
        self.assertEqual(
            self.complete("checkout", ""), ["HEAD", "feature", "main", "v1"]
        )
        self.assertEqual(self.complete("merge", "f"), ["feature"])
        self.assertEqual(self.complete("squash", "--strategy", ""), ["blame", "diff"])
        self.assertEqual(self.complete("branch", "-d", "fe"), ["feature"])
        self.assertEqual(self.complete("log", "--oneline", "v"), ["v1"])
        self.assertEqual(self.complete("commit", "-m", ""), [])

    def test_paths(self):
        self.assertEqual(
            self.complete("add", ""), ["domains.jsonl", "notes.md", "src/"]
        )
        self.assertEqual(self.complete("add", "src/"), ["src/app.py"])
        self.assertEqual(self.complete("add", "notes.md", "s"), ["src/"])  # nargs="+"
        self.assertEqual(
            self.complete("blame", "", cwd=self.cwd / "src"), ["app.py"]
        )  # tracked, relative to where you are

    def test_subcommand_aware(self):
        self.assertEqual(
            self.complete("domain", ""), ["list", "add", "set", "pin", "rm"]
        )
        self.assertEqual(self.complete("domain", "set", "n"), ["numpy"])
        self.assertEqual(self.complete("domain", "add", "x", "f"), ["folder"])
        self.assertEqual(self.complete("domain", "add", "n"), [])  # a new name
        numbers = self.complete("undo", "")
        count = len(self.run_ff(self.repo, "journal").splitlines()) - 1  # not 0
        self.assertEqual(numbers, [str(n) for n in range(1, count + 1)])

    def test_directory_option(self):
        self.assertEqual(self.complete("-C", "s"), ["src/"])
        self.assertEqual(self.complete("-C", "src", "che"), ["checkout"])

    def test_outside_a_repository(self):
        self.assertEqual(self.complete("checkout", "", cwd=self.root), [])
        self.assertIn("init", self.complete("in", cwd=self.root))

    def test_completion_command_and_entry_point(self):
        self.assertIn(
            "complete -F _ff_complete ff",
            self.run_ff(self.repo, "completion", "bash"),
        )
        self.assertIn(
            "compdef _ff_complete ff", self.run_ff(self.repo, "completion", "zsh")
        )
        done = subprocess.run(
            [sys.executable, "-m", "ff", "__complete", "--", "merge", "fe"],
            cwd=self.cwd,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": python_path(ff, ii, fancy_data_store, fancy_types)},
        )
        self.assertEqual(done.stdout, "feature\n")
        done = subprocess.run(
            [sys.executable, "-m", "ff", "__complete", "--", "-C", "s"],
            cwd=self.cwd,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": python_path(ff, ii, fancy_data_store, fancy_types)},
        )
        self.assertEqual(done.stdout, "src/\n")
