"""Keeps benchmarks/bench_ff.py working: runs every group at the tiny
scale. It checks that everything runs and round-trips, not how fast."""

import importlib.util
import unittest
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "benchmarks" / "bench_ff.py"


def load_bench():
    spec = importlib.util.spec_from_file_location("bench_ff", BENCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BenchmarkSmokeTest(unittest.TestCase):
    def test_every_group_runs_at_tiny_scale(self):
        bench = load_bench()
        results = bench.run_benchmarks("tiny", list(bench.GROUPS), repeat=1)
        self.assertEqual({r.group for r in results}, set(bench.GROUPS))
        self.assertTrue(all(r.seconds >= 0 for r in results))
        report = bench.format_results(
            results, {"text/hash structure (merkle ids)": 1e-9}
        )
        self.assertIn("[bigfile]", report)
        self.assertIn("slower", report)  # compared against an impossible baseline


if __name__ == "__main__":
    unittest.main()
