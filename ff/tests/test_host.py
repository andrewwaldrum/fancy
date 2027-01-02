"""ff.host with a tool that isn't ff: its own mode variable, config and
cache, commands, completion, errors and piped input."""

import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import pytest

from ff.host import registry as reg
from ff.host.command import CliError, Command
from ff.host.complete import complete, folders, global_options
from ff.host.modes import mode_variable, out_mode_of, out_modes
from ff.host.tool import Tool, run_tool

# region a toy tool


class ToyError(Exception):
    """A toy's own error, shown as a message."""


def run_echo(args) -> object:
    return {"words": args.words}


def run_fail(args) -> object:
    raise ToyError("it broke")


def run_crash(args) -> object:
    raise CliError("used wrongly")


ECHO = Command(
    "echo",
    "say the words back",
    run_echo,
    lambda p: p.add_argument("words", nargs="*"),
    human_lines=lambda r: [" ".join(r["words"])],
    script_lines=lambda r: r["words"],
    piped="words",
    complete={"words": lambda c: ["apple", "apricot", "banana"]},
)
FAIL = Command("fail", "raise a toy error", run_fail)
WRONG = Command("wrong", "raise a usage error", run_crash)


def run_toy(command: Command, args, cwd: Path) -> object:
    return command.run(args)


TOY = Tool(
    name="toy",
    description="A toy tool.",
    run=run_toy,
    core=(ECHO, FAIL, WRONG),
    errors=(ToyError,),
    hidden=(".toy",),
)


@dataclass
class Ran:
    code: int
    out: str
    err: str


def run(*argv: str, stdin: str = "", env: dict | None = None) -> Ran:
    out, err = io.StringIO(), io.StringIO()
    environ = {"TOYOUTMODE": "", "TOY_CONFIG": "/nonexistent", **(env or {})}
    with (
        mock.patch.dict(os.environ, environ),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            code = run_tool(TOY, list(argv), io.StringIO(stdin))
        except SystemExit as exit:
            code = exit.code if isinstance(exit.code, int) else 1
    return Ran(code, out.getvalue(), err.getvalue())


class ToyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(
            os.environ, {"TOY_CACHE": f"{self.tmp.name}/cache.json"}
        )
        patch.start()
        self.addCleanup(patch.stop)


# endregion

# region modes


class TestModes(unittest.TestCase):
    def test_each_tool_has_its_own_mode_and_variable(self):
        self.assertEqual(out_modes("toy"), ("human", "toy", "json", "script"))
        self.assertEqual(mode_variable("toy"), "TOYOUTMODE")
        self.assertEqual(TOY.mode_variable, "TOYOUTMODE")

    def test_no_falling_back_to_another_tools_variable(self):
        self.assertEqual(out_mode_of("toy", [], {"FFOUTMODE": "json"})[0], "human")
        self.assertEqual(out_mode_of("toy", [], {"TOYOUTMODE": "json"})[0], "json")

    def test_another_tools_mode_is_refused(self):
        with self.assertRaises(CliError):
            out_mode_of("toy", ["--outmode=ff"], {})
        self.assertEqual(out_mode_of("toy", ["--outmode=toy"], {})[0], "toy")

    def test_option_beats_variable(self):
        mode, rest = out_mode_of(
            "toy", ["echo", "--outmode=script"], {"TOYOUTMODE": "json"}
        )
        self.assertEqual((mode, rest), ("script", ["echo"]))


# endregion

# region running


class TestRun(ToyCase):
    def test_each_mode(self):
        self.assertEqual(run("echo", "a", "b").out, "a b\n")
        self.assertEqual(run("--outmode=toy", "echo", "a", "b").out, "a b\n")
        self.assertEqual(run("--outmode=script", "echo", "a", "b").out, "a\nb\n")
        self.assertEqual(
            json.loads(run("--outmode=json", "echo", "a").out), {"words": ["a"]}
        )

    def test_variable(self):
        self.assertEqual(
            run("echo", "a", "b", env={"TOYOUTMODE": "script"}).out, "a\nb\n"
        )

    def test_tool_errors_are_messages(self):
        ran = run("fail")
        self.assertEqual((ran.code, ran.out, ran.err), (1, "", "toy: it broke\n"))
        self.assertEqual(run("wrong").err, "toy: used wrongly\n")

    def test_json_errors_on_stdout(self):
        ran = run("--outmode=json", "fail")
        self.assertEqual(
            (ran.code, json.loads(ran.out), ran.err), (1, {"errors": ["it broke"]}, "")
        )
        ran = run("--outmode=json", "nope")
        self.assertEqual(ran.code, 2)
        self.assertIn("nope", json.loads(ran.out)["errors"][0])

    def test_bad_mode(self):
        ran = run("--outmode=xml", "echo")  # refused before parsing
        self.assertEqual(ran.code, 1)
        self.assertIn("xml", ran.err)
        ran = run("echo", env={"TOYOUTMODE": "ff"})
        self.assertEqual(ran.code, 1)
        self.assertIn("TOYOUTMODE", ran.err)

    def test_unknown_command_in_human_mode(self):
        self.assertEqual(run("nope").code, 2)

    def test_help_names_the_tool(self):
        ran = run("-h")
        self.assertEqual(ran.code, 0)
        self.assertIn("usage: toy", ran.out)
        self.assertIn("$TOYOUTMODE", ran.out)

    def test_piped(self):
        self.assertEqual(
            run("--outmode=script", "echo", stdin="x\n\ny\n").out, "x\ny\n"
        )
        self.assertEqual(run("echo", "typed", stdin="piped\n").out, "typed\n")

    def test_an_error_it_doesnt_know_is_raised(self):
        tool = Tool("toy", "", run_toy, core=(FAIL,))  # ToyError isn't its
        with mock.patch.dict(
            os.environ, {"TOYOUTMODE": "", "TOY_CONFIG": "/nonexistent"}
        ):
            with self.assertRaises(ToyError), redirect_stderr(io.StringIO()):
                run_tool(tool, ["fail"], io.StringIO())


# endregion

# region plugins


class TestPlugins(ToyCase):
    def write_plugin(self, text: str) -> Path:
        path = Path(self.tmp.name) / "more.py"
        path.write_text(text)
        config = Path(self.tmp.name) / "config.json"
        config.write_text(json.dumps({"plugins": ["more.py"]}))
        return config

    def test_user_plugin_from_the_tools_config(self):
        config = self.write_plugin(
            "from ff.host.command import Command\n"
            "COMMANDS = [Command('hi', 'say hi', lambda args: 'hi there')]\n"
        )
        with mock.patch.dict(os.environ, {"TOY_CONFIG": str(config)}):
            self.assertEqual(reg.user_config_path(TOY), config)
        ran = run("hi", env={"TOY_CONFIG": str(config)})
        self.assertEqual((ran.code, ran.out), (0, "hi there\n"))
        self.assertEqual(reg.index_path(TOY), Path(self.tmp.name) / "cache.json")
        self.assertTrue(reg.index_path(TOY).is_file())

    def test_plugin_of_the_wrong_command_type_is_a_problem(self):
        @dataclass(frozen=True)
        class Strict(Command):
            pass

        tool = Tool("toy", "", run_toy, command_type=Strict)
        config = self.write_plugin(
            "from ff.host.command import Command\n"
            "COMMANDS = [Command('hi', 'say hi', lambda args: 'hi')]\n"
        )
        with mock.patch.dict(os.environ, {"TOY_CONFIG": str(config)}):
            registry = reg.load(tool)
        self.assertNotIn("hi", registry.commands)
        self.assertIn("Strict", registry.problems[0])

    def test_config_under_xdg(self):
        with mock.patch.dict(os.environ, {"TOY_CONFIG": "", "XDG_CONFIG_HOME": "/x"}):
            self.assertEqual(reg.user_config_path(TOY), Path("/x/toy/config.json"))

    def test_edit_plugins_names_the_tool(self):
        with self.assertRaisesRegex(CliError, "see toy plugin"):
            reg.edit_plugins({}, "gone.py", adding=False, tool="toy")


# endregion

# region completion


class TestComplete(ToyCase):
    def setUp(self):
        super().setUp()
        root = Path(self.tmp.name)
        for name in ("src", "scripts", ".toy", "docs"):
            (root / name).mkdir()
        (root / "file.txt").write_text("")
        self.root = root
        self.registry = reg.load(TOY)

    def complete(self, *words: str) -> list[str]:
        return complete(TOY, self.registry, list(words), self.root)

    def test_commands_and_global_options(self):
        self.assertEqual(self.complete("e"), ["echo"])
        self.assertEqual(self.complete("--outmode=t"), ["--outmode=toy"])
        self.assertNotIn("--outmode=ff", global_options("toy"))

    def test_values(self):
        self.assertEqual(self.complete("echo", "ap"), ["apple", "apricot"])
        self.assertEqual(self.complete("--outmode=json", "echo", "b"), ["banana"])
        self.assertEqual(self.complete("nope", ""), [])

    def test_folders_skip_hidden(self):
        self.assertEqual(self.complete("-C", "s"), ["scripts/", "src/"])
        self.assertEqual(self.complete("-C", ""), ["docs/", "scripts/", "src/"])
        self.assertEqual(folders(self.root / "missing", ""), [])
        self.assertEqual(self.complete("-C", "src", "e"), ["echo"])


# endregion

# region performance


@pytest.mark.performance
class TestPerformance(ToyCase):
    def test_many_piped_items(self):
        items = "".join(f"item{i}\n" for i in range(10_000))
        start = time.perf_counter()
        ran = run("--outmode=script", "echo", stdin=items)
        took = time.perf_counter() - start
        self.assertEqual(len(ran.out.splitlines()), 10_000)
        print(f"\ntoy echo of 10,000 piped items: {took:.3f}s")


# endregion
