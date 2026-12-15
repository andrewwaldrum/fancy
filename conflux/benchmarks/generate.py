"""Procedurally generated file trees: random, but the same every time.

A `Shape` describes a tree: how many files, how deep and wide the folders
go, how big the files are, and how many are binary. `generate` writes it.
Everything comes from the shape's seed, and each file's content from the
seed and the file's path, so the same shape always writes the same bytes,
and changing one file's size doesn't change any other file.

`mutate` edits a generated tree the way people do (edit some lines,
append, delete files, add files), also deterministically, so a benchmark
has something to commit, diff, and merge.

Run it to write a tree by hand:

    python3.12 benchmarks/generate.py OUT --files 1000 --depth 3 --fanout 6
"""

from __future__ import annotations

import argparse
import hashlib
import math
import random
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

Bytes = int
"""A size in bytes."""

Seed = int

KB, MB, GB = 1024, 1024**2, 1024**3
CHUNK: Bytes = 4 * MB  # large files are written in pieces of about this size

WORDS = (
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
    "omicron pi rho sigma tau upsilon phi chi psi omega merge change replica "
    "clock order history commit branch tree blob line value state sync"
).split()


@dataclass(frozen=True)
class SizeRange:
    """File sizes, spread evenly on a log scale between `low` and `high`."""

    low: Bytes
    high: Bytes

    def pick(self, rng: random.Random) -> Bytes:
        if self.low >= self.high:
            return self.high
        low, high = math.log(max(self.low, 1)), math.log(self.high)
        return int(math.exp(rng.uniform(low, high)))

    def capped(self, limit: Bytes) -> SizeRange:
        return SizeRange(min(self.low, limit), min(self.high, limit))


@dataclass(frozen=True)
class Shape:
    """A file tree to generate.

    Attributes:
        name: What the tree is called in reports.
        files: How many files.
        depth: How many folder levels below the root (0: all at the root).
        fanout: How many subfolders each folder has.
        sizes: The range of file sizes.
        binary: The fraction of files that are binary (0 to 1).
        seed: Everything random comes from it.
    """

    name: str
    files: int
    depth: int = 2
    fanout: int = 4
    sizes: SizeRange = field(default_factory=lambda: SizeRange(KB, 8 * KB))
    binary: float = 0.0
    seed: Seed = 1


@dataclass(frozen=True)
class FileSpec:
    """One file of a shape: where it goes, how big it is, and what kind."""

    path: str
    size: Bytes
    binary: bool


@dataclass(frozen=True)
class TreeStats:
    files: int
    text_files: int
    binary_files: int
    bytes: Bytes
    largest: Bytes
    folders: int


# ===================================================================
# Deterministic randomness
# ===================================================================


def rng_for(seed: Seed, *keys: object) -> random.Random:
    """A generator that depends only on the seed and the keys."""
    digest = hashlib.sha256(repr((seed, *keys)).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def folders(shape: Shape) -> list[str]:
    """Every folder of the shape, the root ("") first."""
    found, level = [""], [""]
    for depth in range(shape.depth):
        level = [
            f"{parent}d{depth}_{i}/" for parent in level for i in range(shape.fanout)
        ]
        found += level
    return found


def layout(shape: Shape, max_size: Bytes | None = None) -> list[FileSpec]:
    """The files of a shape, with no I/O."""
    rng = rng_for(shape.seed, shape.name, "layout")
    places = folders(shape)
    sizes = shape.sizes.capped(max_size) if max_size else shape.sizes
    specs = []
    for n in range(shape.files):
        binary = rng.random() < shape.binary
        ext = "bin" if binary else rng.choice(["txt", "py", "md", "json"])
        specs.append(
            FileSpec(f"{rng.choice(places)}f{n:06d}.{ext}", sizes.pick(rng), binary)
        )
    return specs


# ===================================================================
# Content
# ===================================================================


def text_chunks(rng: random.Random, size: Bytes) -> Iterator[bytes]:
    """Lines of words, numbered so no two lines are the same, about `size`
    bytes in all, in pieces of about CHUNK bytes."""
    pool = [
        " ".join(rng.choices(WORDS, k=rng.randint(2, 10))) for _ in range(997)
    ]  # a pool of line bodies keeps big files fast to write
    written, number = 0, 0
    while written < size:
        lines = []
        budget = min(CHUNK, size - written)
        used = 0
        for body in rng.choices(pool, k=max(1, budget // 40)):
            line = f"{number:08d} {body}\n"
            lines.append(line)
            used += len(line)
            number += 1
            if used >= budget:
                break
        chunk = "".join(lines).encode()[: size - written]
        if not chunk.endswith(b"\n"):
            chunk = chunk[:-1] + b"\n"
        written += len(chunk)
        yield chunk


def binary_chunks(rng: random.Random, size: Bytes) -> Iterator[bytes]:
    """Random bytes, starting with a zero byte so they read as binary."""
    written = 0
    while written < size:
        n = min(CHUNK, size - written)
        chunk = rng.randbytes(n)
        if written == 0:
            chunk = b"\x00" + chunk[1:]
        written += n
        yield chunk


def chunks(shape: Shape, spec: FileSpec, version: int = 0) -> Iterator[bytes]:
    rng = rng_for(shape.seed, spec.path, version)
    make = binary_chunks if spec.binary else text_chunks
    return make(rng, spec.size)


def write_file(path: Path, pieces: Iterable[bytes]) -> Bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with path.open("wb") as out:
        for piece in pieces:
            out.write(piece)
            total += len(piece)
    return total


# ===================================================================
# Trees
# ===================================================================


def stats(specs: list[FileSpec], sizes: list[Bytes]) -> TreeStats:
    binary = sum(s.binary for s in specs)
    return TreeStats(
        files=len(specs),
        text_files=len(specs) - binary,
        binary_files=binary,
        bytes=sum(sizes),
        largest=max(sizes, default=0),
        folders=len({s.path.rpartition("/")[0] for s in specs}),
    )


def generate(shape: Shape, root: Path, max_size: Bytes | None = None) -> TreeStats:
    """Writes the shape's files under `root`.

    Args:
        shape: The tree.
        root: Where to write it.
        max_size: No file is bigger than this.
    """
    specs = layout(shape, max_size)
    sizes = [write_file(root / s.path, chunks(shape, s)) for s in specs]
    return stats(specs, sizes)


@dataclass(frozen=True)
class Mutation:
    """How much of a tree `mutate` changes, as fractions of its files.

    Attributes:
        edit: Text files that get a few lines replaced and some appended.
        delete: Files deleted.
        add: New files, as a fraction of the existing count.
        rewrite: Binary files rewritten whole.
    """

    edit: float = 0.05
    delete: float = 0.01
    add: float = 0.01
    rewrite: float = 0.05


@dataclass(frozen=True)
class MutationStats:
    edited: int
    deleted: int
    added: int
    rewritten: int


LINE_NUMBER = re.compile(rb"^\d{8} ")


def edit_text(data: bytes, rng: random.Random) -> bytes:
    """Replaces a few lines and appends a few, as a person might."""
    lines = data.splitlines(keepends=True)
    for _ in range(min(3, len(lines))):
        i = rng.randrange(len(lines))
        lines[i] = f"edited {rng.getrandbits(32):08x} {rng.choice(WORDS)}\n".encode()
    lines += [
        f"appended {rng.getrandbits(32):08x} {' '.join(rng.choices(WORDS, k=4))}\n".encode()
        for _ in range(rng.randint(1, 3))
    ]
    return b"".join(lines)


def mutate(
    root: Path,
    seed: Seed,
    mutation: Mutation = Mutation(),
    *,
    tag: str = "m",
    exclude: Iterable[str] = (".cc",),
    max_size: Bytes = 64 * KB,
) -> MutationStats:
    """Edits the files under `root`, deterministically for the same files
    and seed.

    Args:
        root: The tree.
        seed: Where the randomness comes from.
        mutation: How much to change.
        tag: Names new files, so two mutations of one tree add different
            files.
        exclude: Top-level folders to leave alone.
        max_size: The largest new file.
    """
    rng = rng_for(seed, tag, "mutate")
    skip = set(exclude)
    paths = sorted(
        p
        for p in root.rglob("*")
        if p.is_file() and p.relative_to(root).parts[0] not in skip
    )
    text = [p for p in paths if p.suffix != ".bin"]
    binary = [p for p in paths if p.suffix == ".bin"]

    def sample(items: list[Path], fraction: float) -> list[Path]:
        k = min(len(items), math.ceil(len(items) * fraction)) if fraction else 0
        return rng.sample(items, k)

    edited = sample(text, mutation.edit)
    for path in edited:
        path.write_bytes(edit_text(path.read_bytes(), rng))
    rewritten = sample(binary, mutation.rewrite)
    for path in rewritten:
        write_file(path, binary_chunks(rng, path.stat().st_size))
    untouched = sorted(set(paths) - set(edited) - set(rewritten))
    deleted = sample(untouched, mutation.delete)
    for path in deleted:
        path.unlink()
    places = sorted({p.parent for p in paths} or {root})
    added = math.ceil(len(paths) * mutation.add) if mutation.add else 0
    for n in range(added):
        where = rng.choice(places) / f"{tag}{n:05d}.txt"
        write_file(where, text_chunks(rng, rng.randint(KB // 4, max_size)))
    return MutationStats(len(edited), len(deleted), added, len(rewritten))


# ===================================================================
# Command line
# ===================================================================


def parse_size(text: str) -> Bytes:
    """Reads "500MB", "64k", "1.5G", or a plain number of bytes."""
    match = re.fullmatch(r"\s*([\d.]+)\s*([kmg]?)i?b?\s*", text.lower())
    if not match:
        raise ValueError(f"not a size: {text!r}")
    number, unit = match.groups()
    return int(float(number) * {"": 1, "k": KB, "m": MB, "g": GB}[unit])


def show_size(size: Bytes) -> str:
    for unit, scale in (("GB", GB), ("MB", MB), ("KB", KB)):
        if size >= scale:
            return f"{size / scale:.1f}{unit}"
    return f"{size}B"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write a generated file tree.")
    parser.add_argument("out", type=Path)
    parser.add_argument("--files", type=int, default=100)
    parser.add_argument("--depth", type=int, default=2)
    parser.add_argument("--fanout", type=int, default=4)
    parser.add_argument("--min-size", type=parse_size, default=KB)
    parser.add_argument("--max-size", type=parse_size, default=8 * KB)
    parser.add_argument("--binary", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args(argv)
    shape = Shape(
        "cli",
        args.files,
        args.depth,
        args.fanout,
        SizeRange(args.min_size, args.max_size),
        args.binary,
        args.seed,
    )
    found = generate(shape, args.out)
    print(f"{found.files} files, {show_size(found.bytes)} in {args.out}")


if __name__ == "__main__":
    main()
