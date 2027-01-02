"""Output modes: git (the default), json (the result itself), and script
(the least lines); FFOUTMODE overrides the default, --outmode both."""

import base64
import io
import json
import os
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import pytest

from ff import cli, commands
from ff import journal as jr
from ff.host import modes, piped
from ff.plugin import Command, lines_of, no_lines
from ff.repo import open_repo, resolve
from ff.testing import Sandbox

OUT_MODE_VARIABLE = cli.FF.mode_variable

# region: choosing the mode


class ChooseModeTests(unittest.TestCase):
    def test_the_default_is_git(self):
        self.assertEqual(modes.out_mode_of("ff", ["status"], {}), ("human", ["status"]))

    def test_the_variable_overrides_the_default(self):
        self.assertEqual(
            modes.out_mode_of("ff", ["status"], {OUT_MODE_VARIABLE: "json"})[0], "json"
        )

    def test_an_empty_variable_is_unset(self):
        self.assertEqual(modes.out_mode_of("ff", ["status"], {OUT_MODE_VARIABLE: ""})[0], "human")

    def test_the_option_overrides_the_variable(self):
        env = {OUT_MODE_VARIABLE: "json"}
        self.assertEqual(
            modes.out_mode_of("ff", ["--outmode=script", "status"], env), ("script", ["status"])
        )

    def test_the_option_anywhere_before_the_double_dash(self):
        for argv in (
            ["--outmode=json", "-C", "x", "log"],
            ["-C", "x", "--outmode=json", "log"],
            ["-C", "x", "log", "--outmode=json"],
            ["-C", "x", "log", "--outmode", "json"],
        ):
            with self.subTest(argv):
                self.assertEqual(
                    modes.out_mode_of("ff", argv, {}), ("json", ["-C", "x", "log"])
                )

    def test_the_last_option_wins(self):
        argv = ["--outmode=json", "log", "--outmode=script"]
        self.assertEqual(modes.out_mode_of("ff", argv, {})[0], "script")

    def test_after_the_double_dash_it_is_an_argument(self):
        argv = ["__x", "--", "--outmode=json"]
        self.assertEqual(modes.out_mode_of("ff", argv, {}), ("human", argv))

    def test_ff_is_a_mode(self):
        self.assertEqual(modes.out_mode_of("ff", ["--outmode=ff"], {})[0], "ff")
        self.assertEqual(modes.out_mode_of("ff", [], {OUT_MODE_VARIABLE: "ff"})[0], "ff")

    def test_an_unknown_mode_is_refused(self):
        with self.assertRaisesRegex(
            cli.CliError, "unknown output mode 'yaml' in --outmode"
        ):
            modes.out_mode_of("ff", ["--outmode=yaml"], {})
        with self.assertRaisesRegex(cli.CliError, "in FFOUTMODE"):
            modes.out_mode_of("ff", [], {OUT_MODE_VARIABLE: "JSON"})  # modes are lower case
        with self.assertRaisesRegex(cli.CliError, "unknown output mode ''"):
            modes.out_mode_of("ff", ["--outmode="], {})

    def test_the_option_needs_a_mode(self):
        with self.assertRaisesRegex(cli.CliError, "needs a mode"):
            modes.out_mode_of("ff", ["log", "--outmode"], {})


# endregion

# region: showing a result


def command(human=lines_of, script=None):
    return Command("x", "x", lambda ctx: None, human_lines=human, script_lines=script)


class ShowTests(unittest.TestCase):
    def test_json_is_the_result_itself(self):
        result = {"b": [1, "é"], "a": None}
        lines = modes.lines_for(command(no_lines), result, "json")
        self.assertEqual(json.loads("\n".join(lines)), result)
        self.assertIn("é", "\n".join(lines))  # not escaped

    def test_json_shows_nothing_as_null(self):
        self.assertEqual(modes.lines_for(command(), None, "json"), ["null"])

    def test_json_writes_bytes_as_base64(self):
        lines = modes.lines_for(command(), {"body": b"\x00\xff"}, "json")
        self.assertEqual(json.loads("\n".join(lines)), {"body": "AP8="})

    def test_script_falls_back_to_the_human_lines(self):
        shown = command(human=lambda r: ["human"])
        self.assertEqual(modes.lines_for(shown, 1, "script"), ["human"])
        shown = command(human=lambda r: ["human"], script=lambda r: ["script"])
        self.assertEqual(modes.lines_for(shown, 1, "script"), ["script"])
        self.assertEqual(modes.lines_for(shown, 1, "human"), ["human"])

    def test_plain_lines(self):
        self.assertEqual(lines_of(None), [])
        self.assertEqual(lines_of("a\nb"), ["a", "b"])
        self.assertEqual(lines_of(["a", 1]), ["a", "1"])
        self.assertEqual(lines_of({"k": "v"}), ["k: v"])
        self.assertEqual(lines_of(3), ["3"])
        self.assertEqual(lines_of(b"raw"), b"raw")

    def test_write_lines(self):
        out = io.StringIO()
        modes.write_lines([], out)
        self.assertEqual(out.getvalue(), "")
        modes.write_lines(["a", "b"], out)
        self.assertEqual(out.getvalue(), "a\nb\n")

    def test_bytes_go_to_the_buffer_as_they_are(self):
        buffer = io.BytesIO()
        out = io.TextIOWrapper(buffer)
        out.write("text first ")
        modes.write_lines(b"\x00raw", out)
        self.assertEqual(buffer.getvalue(), b"text first \x00raw")

    def test_bytes_on_a_text_only_stream_are_decoded(self):
        out = io.StringIO()
        modes.write_lines(b"caf\xc3\xa9 \xff", out)
        self.assertEqual(out.getvalue(), "café \ufffd")


# endregion

# region: the commands, in each mode


class ModeSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.init()
        self.commit_file(self.repo, "kept.txt", "kept\n")
        self.commit_file(self.repo, "gone.txt", "gone\n")

    def ff(self, *args, ok=True, stdin=""):
        return self.run_ff(self.repo, *args, ok=ok, stdin=stdin)

    def json(self, *args, stdin=""):
        return json.loads(self.ff("--outmode=json", *args, stdin=stdin))

    def script(self, *args, stdin=""):
        return self.ff("--outmode=script", *args, stdin=stdin).splitlines()


class CommandModeTests(ModeSandbox):
    def test_add_in_script_mode_prints_what_it_added(self):
        self.write(f"{self.repo}/a.txt", "a\n")
        self.write(f"{self.repo}/b.txt", "b\n")
        self.assertEqual(self.script("add", "a.txt", "b.txt"), ["a.txt", "b.txt"])
        self.assertEqual(self.script("add", "a.txt"), [])  # nothing new to stage

    def test_add_in_git_mode_prints_nothing(self):
        self.write(f"{self.repo}/a.txt", "a\n")
        self.assertEqual(self.ff("add", "a.txt"), "")

    def test_status_in_script_mode_is_a_letter_and_a_path(self):
        self.write(f"{self.repo}/kept.txt", "changed\n")
        (self.root / self.repo / "gone.txt").unlink()
        self.write(f"{self.repo}/new.txt", "new\n")
        self.write(f"{self.repo}/loose.txt", "loose\n")
        self.ff("add", "new.txt")
        self.assertEqual(
            self.script("status"),
            ["D gone.txt", "M kept.txt", "A new.txt", "? loose.txt"],
        )

    def test_status_in_script_mode_shows_what_is_staged_first(self):
        self.write(f"{self.repo}/new.txt", "new\n")
        self.ff("add", "new.txt")
        self.write(f"{self.repo}/new.txt", "newer\n")  # staged A, then modified
        self.assertEqual(self.script("status"), ["A new.txt"])

    def test_a_clean_status_in_script_mode_is_empty(self):
        self.assertEqual(self.script("status"), [])
        self.assertIn("nothing to commit", self.ff("status"))

    def test_status_in_json_mode_is_what_git_mode_shows(self):
        self.write(f"{self.repo}/kept.txt", "changed\n")
        st = self.json("status")
        self.assertEqual(st["branch"], "main")
        self.assertEqual(st["unstaged"], {"kept.txt": "modified"})
        self.assertFalse(st["clean"])
        self.assertIn("modified: kept.txt", self.ff("status"))

    def test_commit_log_and_show(self):
        self.write(f"{self.repo}/a.txt", "a\n")
        self.ff("add", "a.txt")
        [commit] = self.script("commit", "-m", "add a")
        self.assertEqual(self.script("log", "-n", "1"), [commit])
        log = self.json("log")
        self.assertEqual(log["commits"][0]["commit"], commit)
        self.assertEqual(
            [c["message"] for c in log["commits"]],
            ["add a", "write gone.txt", "write kept.txt"],
        )
        self.assertEqual(self.script("show"), ["a.txt"])
        self.assertIn("+a", self.json("show")["diff"])

    def test_diff_in_script_mode_is_the_paths(self):
        self.write(f"{self.repo}/kept.txt", "changed\n")
        self.assertEqual(self.script("diff"), ["kept.txt"])
        self.assertIn("+changed", self.ff("diff"))

    def test_rm_and_restore(self):
        self.assertEqual(self.ff("rm", "gone.txt"), "rm 'gone.txt'\n")
        self.assertEqual(self.script("restore", "--staged", "gone.txt"), ["gone.txt"])

    def test_branch_and_tag(self):
        self.ff("branch", "feature")
        self.assertEqual(self.script("branch"), ["feature", "main"])
        self.assertEqual(
            self.json("branch")["branches"][1], {"name": "main", "current": True}
        )
        self.assertEqual(self.script("checkout", "feature"), ["feature"])
        self.assertEqual(self.script("tag", "v1"), ["v1"])
        self.assertEqual(self.script("tag"), ["v1"])

    def test_the_mode_is_not_journaled(self):
        self.write(f"{self.repo}/a.txt", "a\n")
        self.ff("add", "a.txt", "--outmode=script")
        journal = jr.open_journal(open_repo(self.root / self.repo), cli.execute)
        self.assertEqual(jr.entries(journal)[-1].record.argv, ["add", "a.txt"])

    def test_undo_replays_a_command_run_in_any_mode(self):
        self.write(f"{self.repo}/a.txt", "a\n")
        self.ff("--outmode=json", "add", "a.txt")
        self.ff("--outmode=script", "commit", "-m", "a")
        self.assertIn("Undid", self.ff("undo"))
        self.assertEqual(self.script("status"), ["A a.txt"])

    def test_the_variable_sets_the_mode_and_the_option_overrides_it(self):
        with mock.patch.dict(os.environ, {OUT_MODE_VARIABLE: "script"}):
            self.assertEqual(self.ff("log").split(), self.script("log"))
            self.assertIn("write kept.txt", self.ff("--outmode=human", "log"))

    def test_a_bad_mode_fails_before_anything_runs(self):
        err = self.ff("--outmode=yaml", "commit", "-m", "x", ok=False)
        self.assertIn("unknown output mode 'yaml'", err)
        with mock.patch.dict(os.environ, {OUT_MODE_VARIABLE: "xml"}):
            self.assertIn("in FFOUTMODE", self.ff("status", ok=False))

    def test_errors_go_to_stderr_but_in_json_mode(self):
        for mode in ("human", "ff", "script"):
            with self.subTest(mode):
                self.assertIn("ff: unknown", self.ff(f"--outmode={mode}", "log", "nope", ok=False))

    def test_in_json_mode_errors_are_json_on_stdout(self):
        code, out, err = self.main("--outmode=json", "log", "nope")
        self.assertEqual((code, err), (1, ""))
        [message] = json.loads(out)["errors"]
        self.assertIn("unknown", message)

    def test_in_json_mode_usage_errors_are_json_too(self):
        code, out, err = self.main("--outmode=json", "commit")  # no -m
        self.assertEqual((code, err), (2, ""))
        [message] = json.loads(out)["errors"]
        self.assertIn("ff commit: the following arguments are required: -m", message)
        code, out, _ = self.main("--outmode=json", "no-such-command")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", json.loads(out)["errors"][0])

    def test_usage_errors_in_git_mode_are_argparse_s(self):
        code, out, err = self.main("commit")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("usage: ff commit", err)

    def test_a_bad_mode_has_no_mode_to_be_shown_in(self):
        code, out, err = self.main("--outmode=yaml", "status")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("unknown output mode", err)

    def test_the_ff_mode_is_the_git_mode_for_now(self):
        self.write(f"{self.repo}/kept.txt", "changed\n")
        for argv in (["status"], ["log"], ["diff"], ["branch"]):  # not journal: it grows
            with self.subTest(argv):
                self.assertEqual(self.ff("--outmode=ff", *argv), self.ff(*argv))

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli.main(["-C", str(self.root / self.repo), *argv], stdin=io.StringIO())
            except SystemExit as exit:  # argparse's usage errors, outside json mode
                code = exit.code
        return code, out.getvalue(), err.getvalue()

    def test_cat_file_blob_is_its_bytes_in_git_mode_and_base64_in_json(self):
        repo = open_repo(self.root / self.repo)
        blob = commands.files_of(repo, resolve(repo, "HEAD"))["kept.txt"]
        self.assertEqual(self.ff("cat-file", blob), "kept\n")
        shown = self.json("cat-file", blob)
        self.assertEqual((shown["kind"], shown["id"]), ("blob", blob))
        self.assertEqual(base64.b64decode(shown["body"]), b"kept\n")
        [commit] = self.script("log", "-n", "1")
        self.assertEqual(self.json("cat-file", commit)["kind"], "commit")

    def test_every_builtin_command_result_is_json(self):
        self.ff("branch", "feature")
        self.ff("tag", "v1")
        self.ff("remote", "add", "self", ".")
        runs = [
            ["status"],
            ["log"],
            ["show"],
            ["diff"],
            ["branch"],
            ["tag"],
            ["remote", "-v"],
            ["instance"],
            ["history"],
            ["verify"],
            ["blame", "kept.txt"],
            ["domain"],
            ["config"],
            ["changes", "-p"],
            ["journal"],
            ["plugin"],
            ["completion", "zsh"],
            ["modified"],
            ["untracked"],
            ["issues", "init"],
            ["issues", "new", "A thing"],
            ["issues"],
        ]
        for argv in runs:
            with self.subTest(argv):
                self.json(*argv)
        for argv in runs[:-3]:  # issues init only once
            with self.subTest(argv, mode="script"):
                self.script(*argv)


# endregion

# region: modified, untracked, and piped input


class PipedTests(ModeSandbox):
    def setUp(self):
        super().setUp()
        self.write(f"{self.repo}/kept.txt", "changed\n")
        (self.root / self.repo / "gone.txt").unlink()
        self.write(f"{self.repo}/new.txt", "new\n")
        self.write(f"{self.repo}/sub/deep.txt", "deep\n")

    def test_modified_lists_changed_tracked_files(self):
        self.assertEqual(self.ff("modified"), "kept.txt\n")  # not the deleted one
        self.assertEqual(self.json("modified"), {"modified": ["kept.txt"]})
        self.ff("add", "kept.txt")
        self.assertEqual(self.ff("modified"), "")  # staged now

    def test_untracked_lists_new_files(self):
        self.assertEqual(self.script("untracked"), ["new.txt", "sub/deep.txt"])
        self.assertEqual(self.json("untracked"), {"untracked": ["new.txt", "sub/deep.txt"]})

    def test_paths_are_relative_to_where_you_are(self):
        self.assertEqual(
            self.run_ff(f"{self.repo}/sub", "untracked").split(), ["../new.txt", "deep.txt"]
        )

    def test_modified_pipes_into_add(self):
        listed = self.ff("modified")
        self.assertEqual(self.script("add", stdin=listed), ["kept.txt"])
        self.assertEqual(self.script("status"), ["D gone.txt", "M kept.txt", "? new.txt", "? sub/deep.txt"])

    def test_untracked_pipes_into_add_from_a_subfolder(self):
        listed = self.run_ff(f"{self.repo}/sub", "untracked")
        self.run_ff(f"{self.repo}/sub", "add", stdin=listed)
        self.assertEqual(self.ff("untracked"), "")

    def test_piped_items_are_journaled_as_typed(self):
        self.ff("add", stdin="kept.txt\n\n  new.txt  \n")
        journal = jr.open_journal(open_repo(self.root / self.repo), cli.execute)
        self.assertEqual(jr.entries(journal)[-1].record.argv, ["add", "--", "kept.txt", "new.txt"])
        self.ff("commit", "-m", "piped")
        self.ff("undo")  # the commit
        self.ff("undo")  # the add; replay would run it from the journal
        self.assertEqual(self.script("status")[:2], ["D gone.txt", "M kept.txt"])

    def test_typed_paths_win_over_piped_ones(self):
        self.assertEqual(self.script("add", "new.txt", stdin="kept.txt\n"), ["new.txt"])

    def test_nothing_typed_or_piped_is_an_error(self):
        for command in ("add", "rm", "restore"):
            with self.subTest(command):
                err = self.ff(command, ok=False, stdin="")
                self.assertIn(f"{command}: no paths", err)
        self.assertIn("no paths", self.ff("add", ok=False, stdin="\n  \n"))

    def test_rm_and_restore_take_piped_paths(self):
        self.assertEqual(self.script("restore", stdin="kept.txt\n"), ["kept.txt"])
        self.assertEqual(self.script("rm", "--cached", stdin="gone.txt\n"), ["gone.txt"])

    def test_a_piped_path_that_matches_nothing_is_an_error(self):
        self.assertIn("did not match", self.ff("add", ok=False, stdin="nope.txt\n"))

    def test_a_terminal_is_not_read(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        self.assertFalse(piped.is_piped(Terminal("kept.txt\n")))
        self.assertTrue(piped.is_piped(io.StringIO()))

    def test_an_unreadable_stdin_has_no_items(self):
        class Closed:
            def isatty(self):
                return False

            def read(self):
                raise OSError("reading from stdin while output is captured")

        self.assertEqual(piped.read_items(Closed()), [])


# endregion

# region: performance


@pytest.mark.performance
class ModeTimingTests(ModeSandbox):
    def test_piping_a_thousand_paths(self):
        for n in range(1000):
            self.write(f"{self.repo}/many/f{n}.txt", f"{n}\n")
        listed = self.ff("untracked")
        start = time.perf_counter()
        added = self.script("add", stdin=listed)
        took = time.perf_counter() - start
        print(f"add of 1000 piped paths: {took:.3f}s")
        self.assertEqual(len(added), 1000)
        self.assertLess(took, 30.0)

    def test_a_long_log_in_each_mode(self):
        for n in range(100):
            self.commit_file(self.repo, "a.txt", f"{n}\n")
        timings = {}
        for mode in ("human", "ff", "json", "script"):
            start = time.perf_counter()
            self.ff(f"--outmode={mode}", "log")
            timings[mode] = time.perf_counter() - start
        print(f"log of 102 commits: {timings}")
        self.assertLess(max(timings.values()), 5.0)


# endregion
