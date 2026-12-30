"""Where the code under test is, for tests that start Python in a subprocess."""

import os
from pathlib import Path

import conflux

import fancy_data_store
import fancy_types


def python_path() -> str:
    """A PYTHONPATH that finds conflux, fancy_data_store and fancy_types where this test
    imported them from (checkouts side by side, or installed). conflux is a
    namespace package split over ff, pedigree and ii: every part's root."""
    roots = [Path(part).resolve().parent for part in conflux.__path__]
    roots += [Path(m.__file__).resolve().parents[1] for m in (fancy_data_store, fancy_types)]
    return os.pathsep.join(str(root) for root in dict.fromkeys(roots))
