"""Every script in examples/ runs without error."""

import contextlib
import io
import runpy
import unittest
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


class ExampleTests(unittest.TestCase):
    def test_examples_run(self):
        scripts = sorted(EXAMPLES.glob("*.py"))
        self.assertTrue(scripts)
        for script in scripts:
            with self.subTest(script.name), contextlib.redirect_stdout(io.StringIO()):
                runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    unittest.main()
