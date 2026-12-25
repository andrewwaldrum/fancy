"""Where the code under test is, for tests that start Python in a subprocess."""

import os
from pathlib import Path

import conflux
import fancy_types


def python_path() -> str:
    """A PYTHONPATH that finds conflux and fancy_types where this test
    imported them from (two checkouts side by side, or installed)."""
    roots = [Path(m.__file__).resolve().parents[1] for m in (conflux, fancy_types)]
    return os.pathsep.join(str(root) for root in roots)
