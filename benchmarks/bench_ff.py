"""Timing benchmarks for ff and the layers under it.

Each benchmark times one expensive operation on deterministic data and
reports the best of --repeat runs, with a throughput figure where it makes
sense. Groups:

    text    one large text file: decode -> store -> hash -> save -> load ->
            restore bytes, plus a one-line edit (incremental save and diff)
    json    one large JSON file, same steps through the parsed (structured) path
    repo    ff commands on a working tree of many files: add, status, commit,
            commit -a, checkout, archive/unarchive
    bigfile ff commands on one large file: add, commit, and checkout that
            rebuilds the file from its stored lines

Usage:
    python benchmarks/bench_ff.py                     # scale "small"
    python benchmarks/bench_ff.py -s medium -r 3      # bigger, best of 3
    python benchmarks/bench_ff.py -g text -g json     # only some groups
    python benchmarks/bench_ff.py -o before.json      # save results
    python benchmarks/bench_ff.py -c before.json      # compare against them

Run from the repo root (it puts src/ on the path if fancy isn't installed).
"""

import argparse
import json
import platform
import random
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

try:
    import fancy
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    import fancy

from fancy.ff import (
    changes,
    decode_file,
    diff_trees,
    encode_file,
    lookup,
    run,
    tree_store,
)
from fancy.gen_data import generate
from fancy.objects import export_archive, import_archive, load_store, save_store
from fancy.store import diff

SCALES: dict[str, dict[str, int]] = {
    #               lines in the big text file, JSON modules (~93KB each),
    #               files x lines in the repo tree
    "tiny": {"lines": 2_000, "modules": 1, "files": 20, "file_lines": 20},
    "small": {"lines": 50_000, "modules": 10, "files": 200, "file_lines": 100},
    "medium": {"lines": 200_000, "modules": 40, "files": 1_000, "file_lines": 100},
    "large": {"lines": 1_000_000, "modules": 150, "files": 5_000, "file_lines": 100},
}


@dataclass
class Result:
    group: str
    name: str
    seconds: float
    rate: str = ""  # human throughput, e.g. "52.1 MB/s"
    note: str = ""


# ===================================================================
# Data (deterministic)
# ===================================================================

WORDS = (
    "self value store tree node leaf ref key path file data index commit diff "
    "return import def class if else for in not None True False list dict str "
    "int len range print open read write hash object id parent child entry"
).split()
COMMON = ["\n", "    return None\n", "}\n", "        pass\n", "\n", "# ---\n"]


def text_lines(n: int, seed: int = 0) -> list[str]:
    """Code-like lines; about 1 in 5 is a common line, so content repeats
    the way real source does."""
    rng = random.Random(seed)

    def line() -> str:
        if rng.random() < 0.2:
            return rng.choice(COMMON)
        indent = "    " * rng.randint(0, 3)
        return indent + " ".join(rng.choices(WORDS, k=rng.randint(3, 10))) + "\n"

    return [line() for _ in range(n)]


def text_bytes(n: int, seed: int = 0) -> bytes:
    return "".join(text_lines(n, seed)).encode()


def json_bytes(modules: int) -> bytes:
    data = {"modules": [generate(width=3, depth=4, seed=i) for i in range(modules)]}
    return (json.dumps(data, indent=2) + "\n").encode()


def edit_json(data: bytes) -> bytes:
    """`data` with one value in the middle module changed, same formatting."""
    value = json.loads(data)
    modules = value["modules"]
    modules[len(modules) // 2]["edited"] = True
    return (json.dumps(value, indent=2) + "\n").encode()


def edit_line(data: bytes, at: float = 0.5) -> bytes:
    """`data` with one line in the middle changed."""
    lines = data.split(b"\n")
    i = int(len(lines) * at)
    lines[i] = lines[i] + b" # edited"
    return b"\n".join(lines)


# ===================================================================
# Timing
# ===================================================================


def best_of(
    repeat: int, fn: Callable[[Any], Any], setup: Callable[[], Any] = lambda: None
):
    """(best seconds, last result). `setup` runs untimed before each run and
    its return value is passed to `fn`, so stateful steps start fresh."""
    best, result = float("inf"), None
    for _ in range(repeat):
        arg = setup()
        start = time.perf_counter()
        result = fn(arg)
        best = min(best, time.perf_counter() - start)
    return best, result


def mb_per_s(nbytes: int, seconds: float) -> str:
    return f"{nbytes / 1e6 / seconds:,.1f} MB/s" if seconds else ""


def per_s(count: int, what: str, seconds: float) -> str:
    return f"{count / seconds:,.0f} {what}/s" if seconds else ""


def count_files(folder: Path) -> int:
    return sum(1 for p in folder.rglob("*") if p.is_file())


def fresh_dir(base: Path, name: str) -> Path:
    path = base / name
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    return path


# ===================================================================
# Benchmarks
# ===================================================================


def bench_file(
    group: str, data: bytes, edited: bytes, fmt: str, tmp: Path, repeat: int
) -> list[Result]:
    """One file through every layer: what `ff add` + `ff commit` + checkout
    do to it, step by step."""
    size, results = len(data), []
    add = lambda name, secs, rate="", note="": results.append(
        Result(group, name, secs, rate, note)
    )

    secs, value = best_of(repeat, lambda _: decode_file(data, fmt))
    lines = f", {len(value):,} lines" if fmt == "text" else ""
    add(
        "decode bytes -> value",
        secs,
        mb_per_s(size, secs),
        f"{size / 1e6:.1f} MB{lines}",
    )

    secs, tree = best_of(repeat, lambda _: tree_store({"f": value}))
    add("build store (+ leaf hashes)", secs, mb_per_s(size, secs))

    secs, _ = best_of(repeat, lambda t: t.id, setup=lambda: tree_store({"f": value}))
    add("hash structure (merkle ids)", secs, mb_per_s(size, secs))

    objdir = tmp / f"{group}-objects"
    secs, _ = best_of(
        repeat, lambda d: save_store(d, tree), setup=lambda: fresh_dir(tmp, objdir.name)
    )
    objects = count_files(objdir)
    add(
        "save, cold (write objects)",
        secs,
        per_s(objects, "obj", secs),
        f"{objects:,} objects",
    )

    secs, _ = best_of(repeat, lambda _: save_store(objdir, tree))
    add("save, warm (all present)", secs, "", "pruned at the root")

    secs, loaded = best_of(repeat, lambda _: load_store(objdir, tree.id))
    add("load store from objects", secs, per_s(objects, "obj", secs))

    secs, restored = best_of(
        repeat, lambda _: encode_file(lookup(load_store(objdir, tree.id), "f"))
    )
    assert restored == data, "restore is not byte-identical"
    add("restore bytes (load+rebuild)", secs, mb_per_s(size, secs), "byte-identical")

    new_value = decode_file(edited, fmt)
    new_tree = tree_store({"f": new_value})
    new_tree.id

    def copy_objects_dir() -> Path:
        target = tmp / f"{group}-objects-edit"
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(objdir, target)
        return target

    secs, _ = best_of(repeat, lambda d: save_store(d, new_tree), setup=copy_objects_dir)
    written = count_files(tmp / f"{group}-objects-edit") - objects
    add("save after a small edit", secs, "", f"{written:,} new objects")

    secs, _ = best_of(repeat, lambda _: changes(tree, new_tree))
    add("changes (id walk)", secs, "", "which files differ")

    secs, out = best_of(repeat, lambda _: diff(tree, new_tree))
    add("store diff (aligned)", secs, "", f"{len(out)} change(s)")

    secs, _ = best_of(repeat, lambda _: diff_trees(tree, new_tree))
    add("diff_trees (ff diff output)", secs)
    return results


def bench_text(scale: dict, tmp: Path, repeat: int) -> list[Result]:
    data = text_bytes(scale["lines"])
    return bench_file("text", data, edit_line(data), "text", tmp, repeat)


def bench_json(scale: dict, tmp: Path, repeat: int) -> list[Result]:
    data = json_bytes(scale["modules"])
    return bench_file("json", data, edit_json(data), "json", tmp, repeat)


def ff(root: Path, *argv: str) -> str:
    return run(list(argv), root)


def bench_repo(scale: dict, tmp: Path, repeat: int) -> list[Result]:
    """ff commands on a tree of many files in nested directories."""
    files, per_file = scale["files"], scale["file_lines"]
    results: list[Result] = []
    add = lambda name, secs, rate="", note="": results.append(
        Result("repo", name, secs, rate, note)
    )

    def make_tree(root: Path) -> int:
        total = 0
        for i in range(files):
            path = root / f"pkg{i % 10}" / f"mod{i // 10 % 10}" / f"file{i}.py"
            path.parent.mkdir(parents=True, exist_ok=True)
            data = text_bytes(per_file, seed=i)
            path.write_bytes(data)
            total += len(data)
        return total

    def new_repo() -> Path:
        root = fresh_dir(tmp, "repo")
        ff(root, "init")
        make_tree(root)
        return root

    size = make_tree(fresh_dir(tmp, "sizing"))
    note = f"{files:,} files, {size / 1e6:.1f} MB"

    secs, _ = best_of(repeat, lambda r: ff(r, "add", "."), setup=new_repo)
    add("add . (initial)", secs, per_s(files, "files", secs), note)

    def staged() -> Path:
        root = new_repo()
        ff(root, "add", ".")
        return root

    secs, _ = best_of(repeat, lambda r: ff(r, "commit", "-m", "init"), setup=staged)
    add("commit (initial)", secs)

    root = tmp / "repo"  # left committed by the last run
    secs, _ = best_of(repeat, lambda _: ff(root, "status"))
    add(
        "status (clean)",
        secs,
        per_s(files, "files", secs),
        "re-reads and hashes the tree",
    )

    target = root / "pkg0" / "mod0" / "file0.py"
    original = target.read_bytes()
    target.write_bytes(edit_line(original))
    secs, _ = best_of(repeat, lambda _: ff(root, "status"))
    add("status (1 file modified)", secs)

    secs, _ = best_of(repeat, lambda _: ff(root, "diff"))
    add("diff (1 file modified)", secs)

    def edited() -> int:
        target.write_bytes(edit_line(target.read_bytes()))
        return 0

    secs, _ = best_of(repeat, lambda _: ff(root, "commit", "-am", "edit"), setup=edited)
    add("commit -a (1 file modified)", secs)

    ff(root, "branch", "other", "HEAD~1")
    secs, _ = best_of(
        repeat,
        lambda _: (ff(root, "checkout", "other"), ff(root, "checkout", "main")),
    )
    add("checkout there and back", secs, "", "2 checkouts, 1 file differs")

    archive = tmp / "repo.json.gz"
    secs, _ = best_of(repeat, lambda _: ff(root, "archive", "-o", str(archive)))
    add("archive -o .json.gz", secs, "", f"{archive.stat().st_size / 1e6:.1f} MB file")

    def empty_repo() -> Path:
        other = fresh_dir(tmp, "repo-import")
        ff(other, "init")
        return other

    secs, _ = best_of(
        repeat, lambda r: ff(r, "unarchive", str(archive)), setup=empty_repo
    )
    add("unarchive into empty repo", secs)
    return results


def bench_bigfile(scale: dict, tmp: Path, repeat: int) -> list[Result]:
    """ff commands on one large file, including checkout rebuilding it from
    its stored lines."""
    data = text_bytes(scale["lines"])
    size, results = len(data), []
    add = lambda name, secs, rate="", note="": results.append(
        Result("bigfile", name, secs, rate, note)
    )

    def new_repo() -> Path:
        root = fresh_dir(tmp, "big")
        ff(root, "init")
        (root / "big.txt").write_bytes(data)
        return root

    secs, _ = best_of(repeat, lambda r: ff(r, "add", "big.txt"), setup=new_repo)
    add("add big.txt", secs, mb_per_s(size, secs), f"{size / 1e6:.1f} MB")

    root = tmp / "big"
    ff(root, "commit", "-m", "v1")
    (root / "big.txt").write_bytes(edit_line(data))
    secs, _ = best_of(repeat, lambda _: ff(root, "status"))
    add("status (file modified)", secs, mb_per_s(size, secs))

    ff(root, "commit", "-am", "v2")
    secs, _ = best_of(
        repeat,
        lambda _: (ff(root, "checkout", "HEAD~1"), ff(root, "checkout", "main")),
    )
    add("checkout v1 and back", secs, mb_per_s(2 * size, secs), "file rebuilt twice")
    assert (root / "big.txt").read_bytes() == edit_line(data)
    return results


GROUPS = {
    "text": bench_text,
    "json": bench_json,
    "repo": bench_repo,
    "bigfile": bench_bigfile,
}


# ===================================================================
# Reporting
# ===================================================================


def format_seconds(s: float) -> str:
    return f"{s * 1000:8.1f} ms" if s < 1 else f"{s:8.2f} s "


def format_delta(now: float, before: float | None) -> str:
    if before is None or before == 0:
        return ""
    change = (now - before) / before * 100
    mark = "  slower" if change > 10 else "  faster" if change < -10 else ""
    return f"{change:+6.0f}%{mark}"


def format_results(results: list[Result], baseline: dict[str, float]) -> str:
    rows, group = [], None
    for r in results:
        if r.group != group:
            group = r.group
            rows.append(f"\n[{group}]")
        delta = format_delta(r.seconds, baseline.get(f"{r.group}/{r.name}"))
        rows.append(
            f"  {r.name:<30} {format_seconds(r.seconds)}  {r.rate:<16} {r.note:<30} {delta}".rstrip()
        )
    return "\n".join(rows).lstrip("\n")


def load_baseline(path: Path | None) -> dict[str, float]:
    if not path:
        return {}
    saved = json.loads(path.read_text())
    return {f"{r['group']}/{r['name']}": r["seconds"] for r in saved["results"]}


def run_benchmarks(scale_name: str, groups: list[str], repeat: int) -> list[Result]:
    scale = SCALES[scale_name]
    with tempfile.TemporaryDirectory(prefix="ff-bench-") as tmp:
        return [r for g in groups for r in GROUPS[g](scale, Path(tmp), repeat)]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="ff timing benchmarks")
    parser.add_argument("-s", "--scale", choices=SCALES, default="small")
    parser.add_argument(
        "-g", "--group", action="append", choices=GROUPS, help="repeatable"
    )
    parser.add_argument("-r", "--repeat", type=int, default=1, help="best of N runs")
    parser.add_argument("-o", "--output", type=Path, help="save results as JSON")
    parser.add_argument("-c", "--compare", type=Path, help="JSON from an earlier -o")
    args = parser.parse_args(argv)

    groups = args.group or list(GROUPS)
    baseline = load_baseline(args.compare)
    print(
        f"ff benchmarks: scale={args.scale} {SCALES[args.scale]} repeat={args.repeat}"
    )
    print(f"python {platform.python_version()} on {platform.platform()}\n")
    started = time.perf_counter()
    results = run_benchmarks(args.scale, groups, args.repeat)
    print(format_results(results, baseline))
    print(f"\ntotal {time.perf_counter() - started:.1f}s")

    if args.output:
        args.output.write_text(
            json.dumps(
                {
                    "scale": args.scale,
                    "repeat": args.repeat,
                    "python": platform.python_version(),
                    "version": fancy.__version__,
                    "when": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "results": [asdict(r) for r in results],
                },
                indent=2,
            )
            + "\n"
        )
        print(f"saved {args.output}")


if __name__ == "__main__":
    main()
