"""graph: typed edges between named nodes; walks, cycles, what's waiting."""

import unittest

from fancy_types import graph as g


class GraphTests(unittest.TestCase):
    EDGES = (
        g.Edge("a", "depends", "b"),
        g.Edge("b", "depends", "c"),
        g.Edge("a", "depends", "d"),
        g.Edge("x", "parent", "a"),
    )

    def test_walk(self):
        found = list(g.walk(self.EDGES, "a", "depends"))
        self.assertEqual(found, [("b", 1), ("c", 2), ("d", 1)])
        self.assertEqual(
            g.reachable(self.EDGES, "c", "depends", reverse=True), ["b", "a"]
        )
        self.assertEqual(g.sources(self.EDGES, "a", "parent"), ["x"])

    def test_cycles_and_waiting(self):
        self.assertEqual(g.cycles(self.EDGES, "depends"), [])
        looped = self.EDGES + (g.Edge("c", "depends", "a"),)
        self.assertEqual(g.cycles(looped, "depends"), [["a", "b", "c"]])
        done = {"c"}.__contains__
        self.assertEqual(g.waiting_on(self.EDGES, "a", "depends", done), ["b", "d"])


if __name__ == "__main__":
    unittest.main()
