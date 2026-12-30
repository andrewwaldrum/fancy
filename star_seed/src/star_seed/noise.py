"""Noise: deterministic integer hashing, value noise, and fractal sums.

Everything is integer arithmetic on the seed and coordinates, so every
peer (and every Python) makes the same world. No `random`, no floats in
the hash.
"""

from __future__ import annotations

import math
from functools import lru_cache

MASK = (1 << 64) - 1


GOLDEN = 0x9E3779B97F4A7C15


def mix64(z: int) -> int:
    """splitmix64's finalizer: every input bit flips about half the output."""
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9 & MASK
    z = (z ^ (z >> 27)) * 0x94D049BB133111EB & MASK
    return z ^ (z >> 31)


def hash_ints(seed: int, *values: int) -> int:
    """A well-mixed 64-bit hash of a seed and some integers."""
    h = mix64((seed + GOLDEN) & MASK)
    for v in values:
        h = mix64((h + (v & MASK) * GOLDEN + GOLDEN) & MASK)
    return h


def hash_unit(seed: int, *values: int) -> float:
    """A hash as a number in [0, 1)."""
    return (hash_ints(seed, *values) >> 11) / float(1 << 53)


def smooth(t: float) -> float:
    return t * t * (3 - 2 * t)


@lru_cache(maxsize=1 << 18)
def lattice_unit(seed: int, x: int, z: int) -> float:
    """hash_unit at a lattice point, kept: neighbouring columns share them."""
    return hash_unit(seed, x, z)


def value_noise_2d(seed: int, x: float, z: float) -> float:
    """Smooth noise in [0, 1): random values at integer points, blended."""
    x0, z0 = math.floor(x), math.floor(z)
    tx, tz = smooth(x - x0), smooth(z - z0)
    a = lattice_unit(seed, x0, z0)
    b = lattice_unit(seed, x0 + 1, z0)
    c = lattice_unit(seed, x0, z0 + 1)
    d = lattice_unit(seed, x0 + 1, z0 + 1)
    top = a + (b - a) * tx
    bottom = c + (d - c) * tx
    return top + (bottom - top) * tz


def fractal_noise_2d(seed: int, x: float, z: float, octaves: int = 4) -> float:
    """Octaves of value noise, each twice as fine and half as strong: in [0, 1)."""
    total, amplitude, frequency, weight = 0.0, 1.0, 1.0, 0.0
    for octave in range(octaves):
        total += amplitude * value_noise_2d(seed + octave, x * frequency, z * frequency)
        weight += amplitude
        amplitude /= 2
        frequency *= 2
    return total / weight


def ridged_noise_2d(seed: int, x: float, z: float, octaves: int = 4) -> float:
    """Sharp crests where noise crosses its middle: mountain ridges, in [0, 1]."""
    return 1 - abs(2 * fractal_noise_2d(seed, x, z, octaves) - 1)
