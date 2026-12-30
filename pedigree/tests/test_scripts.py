"""pedigree's bash scripts: each parses, and says how to use it when given nothing."""

import subprocess
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class BashTests(unittest.TestCase):
    def test_each_script_parses(self):
        for script in sorted(SCRIPTS.iterdir()):
            if script.suffix or script.name.startswith(".") or script.is_dir():
                continue
            with self.subTest(script.name):
                done = subprocess.run(["bash", "-n", str(script)], capture_output=True)
                self.assertEqual(done.returncode, 0, done.stderr.decode())

    def test_usage_errors(self):
        for name in ("pedigree_diff", "pedigree_tree", "pedigree_good"):
            with self.subTest(name):
                done = subprocess.run([str(SCRIPTS / name)], capture_output=True)
                self.assertEqual(done.returncode, 1)
                self.assertIn(f"{name}: usage", done.stderr.decode())


if __name__ == "__main__":
    unittest.main()
