"""Helpers for testing ff, and tools that plug into it (ii, pedigree).

    Sandbox      a temporary directory to run the ff command line in, end to
                 end, with a fixed author and clock
    python_path  a PYTHONPATH that finds the given packages, for a subprocess
"""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

from ff.cli import main


def python_path(*modules: ModuleType) -> str:
    """A PYTHONPATH that finds each package where it was imported from: the
    folder holding it (a project's src, or site-packages), once each."""
    roots = [Path(module.__file__).resolve().parents[1] for module in modules]
    return os.pathsep.join(str(root) for root in dict.fromkeys(roots))


class Sandbox(unittest.TestCase):
    """Each test gets a temporary directory and a fixed author and clock."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.time = 1_700_000_000
        env = mock.patch.dict(
            os.environ,
            {
                "FF_AUTHOR": "tester",
                "FF_CONFIG": str(self.root / "user-config.json"),
                "FF_CACHE": str(self.root / "plugin-index.json"),
                "FFOUTMODE": "",  # the default, human, whatever the shell says
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def run_ff(self, where, *args, ok=True, stdin=""):
        """Runs ff in `where` (a name under the sandbox), with `stdin` piped
        in. Returns stdout, or stderr if `ok` is False (and checks the exit
        status either way)."""
        self.time += 60
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"FF_TIME": str(self.time)}):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(["-C", str(self.root / where), *args], stdin=io.StringIO(stdin))
        self.assertEqual(
            code,
            0 if ok else 1,
            f"ff {' '.join(args)}\n{out.getvalue()}{err.getvalue()}",
        )
        return out.getvalue() if ok else err.getvalue()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            target.write_bytes(text)
        else:
            target.write_text(text)

    def read(self, path):
        return (self.root / path).read_text()

    def init(self, name="repo"):
        (self.root / name).mkdir()
        self.run_ff(name, "init")
        return name

    def commit_file(self, repo, path, text, message=None):
        self.write(f"{repo}/{path}", text)
        self.run_ff(repo, "add", path)
        return self.run_ff(repo, "commit", "-m", message or f"write {path}")

    def head(self, repo):
        return self.run_ff(repo, "log", "--oneline", "-n", "1").split()[0]
