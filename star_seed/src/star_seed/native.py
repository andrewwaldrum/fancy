"""Native: the hot geometry in Rust (native/, the star_core crate), if
it's built.

fractal.py's and motion.py's hottest functions (which solid piece a point
is in; room, footing, falls, climbs and walks) ask here first: `LIB` is
the library, or None, and then they run their own Python. Both give the
same answers to the last bit (tests/test_native.py checks), so peers
agree whichever they run.

Build it with `scripts/build_native` (it needs cargo; nothing to
download). STAR_SEED_NATIVE=off runs the Python instead; =FILE loads that
library.

The library keeps a mirror of each marks dict it's asked about (by the
dict's identity, the last few), made from the dict's keys and values the
first time. fractal.mark_cell tells it of each change after; a dict that
changed some other way (its size does) is mirrored afresh. A world's
materials come from world.base_material, through a callback, once each.
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import MOTION
from .honeycomb import KINDS, Cell

LIBRARY_NAME = "libstar_core" + (".dylib" if sys.platform == "darwin" else ".so")
ROOT = Path(__file__).resolve().parent
PLACES = (
    ROOT / LIBRARY_NAME,
    ROOT.parents[1] / "native" / "target" / "release" / LIBRARY_NAME,
)
"""Where the library's looked for: beside this file (scripts/build_native
puts it there), and cargo's build in a checkout. The newer's loaded."""
MIRRORS_KEPT = 16
SPLIT_CODE, GONE_CODE = 1, 2
MARK_CODES = {"split": SPLIT_CODE, "gone": GONE_CODE}
KIND_CODES = {kind: i for i, kind in enumerate(KINDS)}

Fetch = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_int, ctypes.c_int64, ctypes.c_int64, ctypes.c_int64
)
F64, I64, PTR = ctypes.c_double, ctypes.c_int64, ctypes.c_void_p
F64S = ctypes.POINTER(ctypes.c_double)


class Ask(ctypes.Structure):
    """What a motion call needs: lib.rs's Ask."""

    _fields_ = [
        ("world", PTR),
        ("marks", PTR),
        ("boxes", F64S),
        ("box_count", ctypes.c_size_t),
        ("support", F64),
        ("fall", F64),
        ("lifts", F64S),
        ("lift_count", ctypes.c_size_t),
    ]


# region loading

SIGNATURES: dict[str, tuple[list, Any]] = {
    "sc_world_new": (
        [I64, I64, I64, Fetch, F64S, ctypes.c_size_t, F64S, ctypes.c_size_t],
        PTR,
    ),
    "sc_world_free": ([PTR], None),
    "sc_marks_new": (
        [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t],
        PTR,
    ),
    "sc_marks_set": ([PTR, I64, I64, I64, I64, I64, I64], None),
    "sc_marks_free": ([PTR], None),
    "sc_cell_at": ([F64, F64, F64, I64, ctypes.POINTER(I64)], None),
    "sc_presence": ([PTR, PTR, I64, I64, I64, I64, I64], I64),
    "sc_leaf_at": ([PTR, PTR, F64, F64, F64, ctypes.POINTER(I64)], I64),
    "sc_cube_solids": (
        [PTR, PTR, I64, I64, I64, F64S, ctypes.c_size_t, ctypes.POINTER(I64)],
        I64,
    ),
    "sc_is_free": ([ctypes.POINTER(Ask), F64, F64, F64, F64, F64], I64),
    "sc_is_supported": ([ctypes.POINTER(Ask), F64, F64, F64, F64], I64),
    "sc_drop": ([ctypes.POINTER(Ask), F64, F64, F64, F64, F64, F64, F64S], None),
    "sc_landing": ([ctypes.POINTER(Ask), F64, F64, F64, F64, F64, F64S], I64),
    "sc_climb": ([ctypes.POINTER(Ask), F64S, F64S, F64, F64, F64S], I64),
    "sc_walk": ([ctypes.POINTER(Ask), F64, F64, F64, F64, F64, F64, F64, F64S], None),
}


def library_path() -> Path | None:
    """The library to load: STAR_SEED_NATIVE's, or the newest built
    (None: off, or none built)."""
    chosen = os.environ.get("STAR_SEED_NATIVE", "")
    if chosen.lower() in ("off", "0", "no", "python"):
        return None
    if chosen:
        return Path(chosen)
    built = [p for p in PLACES if p.exists()]
    return max(built, key=lambda p: p.stat().st_mtime) if built else None


def load_library(path: Path | None) -> ctypes.PyDLL | None:
    """The library, its functions typed (None: no path). PyDLL holds the
    GIL through each call, so the material callback is cheap."""
    if path is None:
        return None
    lib = ctypes.PyDLL(str(path))
    for name, (args, result) in SIGNATURES.items():
        function = getattr(lib, name)
        function.argtypes, function.restype = args, result
    return lib


LIB = load_library(library_path())

# endregion
# region worlds and marks


@dataclass
class NativeWorld:
    """A world's native half, and the callback it asks materials of (kept
    alive while it is)."""

    handle: int
    fetch: Any

    def __del__(self) -> None:
        if LIB is not None and self.handle:
            LIB.sc_world_free(self.handle)
            self.handle = 0


def doubles(values: list[float]) -> Any:
    return (ctypes.c_double * max(1, len(values)))(*values)


def world_of(world: Any) -> int:
    """The native handle of a world, made the first time."""
    made = world.native
    if made is None:
        from .motion import FEET, PROBES
        from .world import base_material

        def fetch(kind: int, x: int, y: int, z: int) -> int:
            return base_material(world, Cell(KINDS[kind], 0, x, y, z))

        callback = Fetch(fetch)
        spec = world.spec
        probes = doubles([float(c) for p in PROBES for c in p])
        feet = doubles([float(c) for f in FEET for c in f])
        handle = LIB.sc_world_new(
            spec.width,
            spec.height,
            spec.depth,
            callback,
            probes,
            len(PROBES),
            feet,
            len(FEET),
        )
        made = world.native = NativeWorld(handle, callback)
    return made.handle


@dataclass
class Mirror:
    """A marks dict and its native mirror: `count` keys when it was last
    in step."""

    marks: dict
    handle: int
    count: int

    def __del__(self) -> None:
        if LIB is not None and self.handle:
            LIB.sc_marks_free(self.handle)
            self.handle = 0


MIRRORS: OrderedDict[int, Mirror] = OrderedDict()


def mirror_marks(marks: dict) -> int:
    """A native mirror of `marks`: kept if it's in step, else made."""
    key = id(marks)
    mirror = MIRRORS.get(key)
    if mirror is not None and mirror.marks is marks and mirror.count == len(marks):
        MIRRORS.move_to_end(key)
        return mirror.handle
    keys = "\n".join(marks).encode()
    values = "\n".join(marks.values()).encode()
    handle = LIB.sc_marks_new(keys, len(keys), values, len(values))
    if not handle:
        raise ValueError("marks the native mirror can't read")
    MIRRORS[key] = Mirror(marks, handle, len(marks))
    MIRRORS.move_to_end(key)
    while len(MIRRORS) > MIRRORS_KEPT:
        MIRRORS.popitem(last=False)
    return handle


def note_mark(marks: dict, cell: Cell, mark: str, was_new: bool) -> None:
    """Tells the mirror of `marks` (if there's one in step) of a change."""
    mirror = MIRRORS.get(id(marks))
    if mirror is None or mirror.marks is not marks:
        return
    if mirror.count + was_new != len(marks):
        del MIRRORS[id(marks)]  # out of step: mirrored afresh when next asked
        return
    LIB.sc_marks_set(
        mirror.handle,
        KIND_CODES[cell.kind],
        cell.level,
        cell.x,
        cell.y,
        cell.z,
        MARK_CODES[mark],
    )
    mirror.count = len(marks)


def forget_mirrors() -> None:
    MIRRORS.clear()


# endregion
# region asking

CELL_OUT = (ctypes.c_int64 * 5)()
CELLS_OUT = (ctypes.c_int64 * (5 * 64))()
POINT_OUT = (ctypes.c_double * 3)()


def cell_of_out(out: Any, at: int = 0) -> Cell:
    return Cell(KINDS[out[at]], out[at + 1], out[at + 2], out[at + 3], out[at + 4])


def cell_at(point: tuple[float, float, float], level: int) -> Cell:
    LIB.sc_cell_at(point[0], point[1], point[2], level, CELL_OUT)
    return cell_of_out(CELL_OUT)


def presence_code(world: Any, marks: dict, cell: Cell) -> int:
    return LIB.sc_presence(
        world_of(world),
        mirror_marks(marks),
        KIND_CODES[cell.kind],
        cell.level,
        cell.x,
        cell.y,
        cell.z,
    )


def leaf_at(world: Any, marks: dict, point: tuple[float, float, float]) -> Cell | None:
    found = LIB.sc_leaf_at(
        world_of(world), mirror_marks(marks), point[0], point[1], point[2], CELL_OUT
    )
    return cell_of_out(CELL_OUT) if found else None


SAMPLES_KEPT: dict[tuple, Any] = {}


def cube_solids(
    world: Any, marks: dict, cube: tuple[int, int, int], samples: tuple
) -> list[Cell]:
    packed = SAMPLES_KEPT.get(samples)
    if packed is None:
        packed = SAMPLES_KEPT[samples] = doubles([c for s in samples for c in s])
    if len(samples) > 64:
        raise ValueError("at most 64 samples a cube")
    count = LIB.sc_cube_solids(
        world_of(world),
        mirror_marks(marks),
        cube[0],
        cube[1],
        cube[2],
        packed,
        len(samples),
        CELLS_OUT,
    )
    return [cell_of_out(CELLS_OUT, 5 * i) for i in range(count)]


BOXES_KEPT: OrderedDict[tuple, Any] = OrderedDict()
LIFTS_KEPT: dict[tuple, Any] = {}


def ask_of(world: Any, state: dict) -> Ask:
    """What a motion call needs, for a state: its marks' mirror, its boxes,
    and motion's numbers as they are now."""
    from .motion import boxes_of, lifts

    boxes = boxes_of(state)
    packed = BOXES_KEPT.get(boxes)
    if packed is None:
        packed = BOXES_KEPT[boxes] = doubles(
            [float(c) for low, high in boxes for c in (*low, *high)]
        )
        while len(BOXES_KEPT) > 64:
            BOXES_KEPT.popitem(last=False)
    heights = lifts()
    lifted = LIFTS_KEPT.get(heights)
    if lifted is None:
        lifted = LIFTS_KEPT[heights] = doubles(list(heights))
    return Ask(
        world_of(world),
        mirror_marks(state["cells"]),
        packed,
        len(boxes),
        MOTION.support,
        MOTION.fall,
        lifted,
        len(heights),
    )


def point_out() -> tuple[float, float, float]:
    return POINT_OUT[0], POINT_OUT[1], POINT_OUT[2]


def is_free(world: Any, state: dict, point: tuple, radius: float, top: float) -> bool:
    return bool(
        LIB.sc_is_free(ask_of(world, state), point[0], point[1], point[2], radius, top)
    )


def is_supported(world: Any, state: dict, point: tuple, radius: float) -> bool:
    return bool(
        LIB.sc_is_supported(ask_of(world, state), point[0], point[1], point[2], radius)
    )


def drop(
    world: Any, state: dict, here: tuple, radius: float, top: float, depth: float
) -> tuple:
    LIB.sc_drop(
        ask_of(world, state), here[0], here[1], here[2], radius, top, depth, POINT_OUT
    )
    return point_out()


def landing(
    world: Any, state: dict, here: tuple, radius: float, top: float
) -> tuple | None:
    fell = LIB.sc_landing(
        ask_of(world, state), here[0], here[1], here[2], radius, top, POINT_OUT
    )
    return point_out() if fell else None


def climb(
    world: Any, state: dict, point: tuple, moved: tuple, radius: float, top: float
) -> tuple | None:
    up = LIB.sc_climb(
        ask_of(world, state),
        doubles(list(point)),
        doubles(list(moved)),
        radius,
        top,
        POINT_OUT,
    )
    return point_out() if up else None


def walk(
    world: Any, state: dict, here: tuple, delta: tuple, radius: float, top: float
) -> tuple:
    LIB.sc_walk(
        ask_of(world, state),
        here[0],
        here[1],
        here[2],
        delta[0],
        delta[1],
        radius,
        top,
        POINT_OUT,
    )
    return point_out()


# endregion
