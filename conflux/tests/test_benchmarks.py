"""The benchmark tools: generated trees are repeatable, and a tiny run
writes a report that compare can read."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

import compare  # noqa: E402
import generate as gen  # noqa: E402
import run as bench  # noqa: E402


def contents(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


class GenerateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.shape = gen.Shape(
            "t", 30, 2, 3, gen.SizeRange(100, 20 * gen.KB), binary=0.3, seed=5
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_same_shape_writes_the_same_bytes(self):
        a = gen.generate(self.shape, self.root / "a")
        b = gen.generate(self.shape, self.root / "b")
        self.assertEqual(a, b)
        self.assertEqual(contents(self.root / "a"), contents(self.root / "b"))
        self.assertEqual(a.files, 30)
        self.assertGreater(a.binary_files, 0)

    def test_another_seed_writes_other_bytes(self):
        gen.generate(self.shape, self.root / "a")
        gen.generate(gen.Shape(**{**vars(self.shape), "seed": 6}), self.root / "b")
        self.assertNotEqual(contents(self.root / "a"), contents(self.root / "b"))

    def test_sizes_are_exact_and_capped(self):
        found = gen.generate(self.shape, self.root, max_size=1000)
        self.assertLessEqual(found.largest, 1000)
        for spec in gen.layout(self.shape, 1000):
            self.assertEqual((self.root / spec.path).stat().st_size, spec.size)

    def test_text_is_text_and_binary_is_binary(self):
        gen.generate(self.shape, self.root)
        for path, data in contents(self.root).items():
            self.assertEqual(path.endswith(".bin"), b"\x00" in data, path)
            if not path.endswith(".bin"):
                self.assertTrue(data.endswith(b"\n"))

    def test_large_files_span_chunks(self):
        size = gen.CHUNK * 2 + 123
        shape = gen.Shape("big", 1, 0, 1, gen.SizeRange(size, size))
        self.assertEqual(gen.generate(shape, self.root).bytes, size)

    def test_mutate_is_repeatable(self):
        for name in "ab":
            gen.generate(self.shape, self.root / name)
            gen.mutate(self.root / name, 9, gen.Mutation(0.5, 0.1, 0.1, 0.5))
        self.assertEqual(contents(self.root / "a"), contents(self.root / "b"))
        before = contents(self.root / "a")
        changed = gen.mutate(self.root / "a", 9, tag="x")
        self.assertNotEqual(contents(self.root / "a"), before)
        self.assertGreater(changed.edited, 0)

    def test_sizes_parse(self):
        self.assertEqual(gen.parse_size("500MB"), 500 * gen.MB)
        self.assertEqual(gen.parse_size("1.5g"), int(1.5 * gen.GB))
        self.assertEqual(gen.parse_size("64k"), 64 * gen.KB)
        self.assertEqual(gen.parse_size("12"), 12)
        with self.assertRaises(ValueError):
            gen.parse_size("lots")


class RunTests(unittest.TestCase):
    def test_a_tiny_run_reports_and_compares(self):
        with tempfile.TemporaryDirectory() as tmp:
            report, (json_path, md_path) = bench.run(
                "tiny",
                only=["many-small", "large-binary"],
                label="test",
                out=Path(tmp),
                progress=lambda _: None,
            )
            self.assertEqual(json.loads(json_path.read_text()), report)
            self.assertIn("## many-small (ok", md_path.read_text())
            [small, binary] = report["scenarios"]
            self.assertEqual(small["status"], "ok", small["steps"])
            self.assertEqual(binary["status"], "ok", binary["steps"])
            ops = [s["op"] for s in small["steps"]]
            self.assertEqual(ops[0], "generate")
            self.assertIn("merge side", ops)
            self.assertGreater(small["repo_bytes"], 0)
            self.assertGreater(small["peak_rss"], 0)
            text = compare.compare(report, report)
            self.assertIn("| many-small | total |", text)
            self.assertNotIn("SLOWER", text)

    def test_rows_and_marks(self):
        old = {"scenarios": [self.scenario("s", a=1.0, b=1.0)]}
        new = {"scenarios": [self.scenario("s", a=2.0, c=1.0)]}
        rows = compare.rows(old, new)
        self.assertEqual(
            [(r.op, r.ratio) for r in rows], [("a", 2.0), ("b", None), ("c", None)]
        )
        self.assertEqual(compare.mark(2.0, 0.1), "SLOWER")
        self.assertEqual(compare.mark(0.5, 0.1), "faster")
        self.assertEqual(compare.mark(1.05, 0.1), "")

    @staticmethod
    def scenario(name, **seconds):
        steps = [
            {"op": op, "kind": "cit", "seconds": s, "ok": True}
            for op, s in seconds.items()
        ]
        return {"name": name, "steps": steps}


if __name__ == "__main__":
    unittest.main()
