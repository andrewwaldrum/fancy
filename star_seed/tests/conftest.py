"""Lets `pytest` run from a checkout: star_seed's src, and fancy_types' beside it."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# TODO is this a conventional pattern?  Feels a bit like a hack to manipulate sys.path directly.  Consider using a virtual environment or PYTHONPATH instead.
sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "fancy_types" / "src")]
