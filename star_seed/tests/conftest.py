"""Lets `pytest` run from a checkout: star_seed's src, and conflux's beside it."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "conflux" / "src")]
