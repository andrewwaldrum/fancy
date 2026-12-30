"""Performance benchmarks for cit, with a report to compare against later.

Each scenario generates a file tree (see generate.py), then runs a fixed
sequence of cit commands on it, timing each: init, add, commit, status,
log, edits, diff, branch, checkout, merge, verify, blame, squash, undo,
clone, and journal. Every command goes through the command line in this
process, as a user's would, so the journal is included.

Each scenario runs in its own process, so one that runs out of time or
memory doesn't stop the rest, and its peak memory is its own.

    python3.12 benchmarks/run.py                       # the standard preset
    python3.12 benchmarks/run.py --preset full         # 500MB large files
    python3.12 benchmarks/run.py --large-size 200MB --only large-text
    python3.12 benchmarks/run.py --label before-refactor
    python3.12 benchmarks/compare.py OLD.json NEW.json

Reports go to benchmarks/reports/: a JSON file to compare, and a Markdown
file to read.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import platform
import resource
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
sys.path[:0] = [str(HERE), str(PROJECT / "src")]

from conflux.vcs.cit_util import find_source_control  # noqa: E402
from conflux.vcs.cli import run_captured  # noqa: E402
from conflux.vcs.repo import DIR  # noqa: E402
from fancy_data_store.source_control import SourceControlError  # noqa: E402
from generate import (  # noqa: E402
    KB,
    MB,
    Bytes,
    Mutation,
    Shape,
    SizeRange,
    TreeStats,
    generate,
    mutate,
    parse_size,
    show_size,
)

REPORTS = HERE / "reports"


# ===================================================================
# Scenarios
# ===================================================================


@dataclass(frozen=True)
class Scenario:
    """A tree to generate and the edits made to it.

    Attributes:
        name: What the report calls it.
        shapes: The trees, each generated in a folder named after it.
        mutation: How much each round of edits changes.
    """

    name: str
    shapes: tuple[Shape, ...]
    mutation: Mutation = Mutation()


@dataclass(frozen=True)
class Preset:
    """Sizes for the scenarios.

    Attributes:
        files: The file count of the many-files scenarios.
        large: The size of a large file.
    """

    files: int
    large: Bytes


PRESETS = {
    "tiny": Preset(files=40, large=64 * KB),
    "quick": Preset(files=1_000, large=10 * MB),
    "standard": Preset(files=5_000, large=100 * MB),
    "full": Preset(files=20_000, large=500 * MB),
}


def scenarios(preset: Preset, seed: int) -> list[Scenario]:
    """Every scenario at the preset's sizes."""
    n, large = preset.files, preset.large
    return [
        Scenario(
            "many-small",
            (Shape("tree", n, 3, 6, SizeRange(100, 4 * KB), seed=seed),),
        ),
        Scenario(
            "large-text",
            (Shape("big", 1, 0, 1, SizeRange(large, large), seed=seed),),
        ),
        Scenario(
            "large-binary",
            (Shape("big", 1, 0, 1, SizeRange(large, large), binary=1.0, seed=seed),),
        ),
        Scenario(
            "mixed",
            (
                Shape("code", n // 5, 3, 5, SizeRange(200, 64 * KB), 0.1, seed),
                Shape(
                    "assets",
                    max(3, n // 500),
                    1,
                    3,
                    SizeRange(large // 50, large // 5),
                    0.5,
                    seed,
                ),
            ),
        ),
        Scenario(
            "wide",
            (Shape("flat", n // 2, 0, 1, SizeRange(100, 2 * KB), seed=seed),),
        ),
        Scenario(
            "deep",
            (Shape("nested", n // 5, 8, 2, SizeRange(100, 2 * KB), seed=seed),),
        ),
    ]


# ===================================================================
# Running one scenario
# ===================================================================


@dataclass(frozen=True)
class Step:
    """One timed step.

    Attributes:
        op: What ran, e.g. "commit" or "mutate".
        kind: "cit" for a cit command, "setup" for generating or editing.
        seconds: Wall time.
        cpu: CPU time of this process.
        ok: Whether it succeeded.
        detail: What went wrong, or a short note.
    """

    op: str
    kind: str
    seconds: float
    cpu: float
    ok: bool = True
    detail: str = ""


Emit = Callable[[dict], None]


def timed(op: str, kind: str, action: Callable[[], tuple[bool, str]]) -> Step:
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        ok, detail = action()
    except Exception as error:  # a failing step is a result, not a crash
        ok, detail = False, f"{type(error).__name__}: {error}"
    return Step(
        op,
        kind,
        round(time.perf_counter() - wall, 4),
        round(time.process_time() - cpu, 4),
        ok,
        detail[-500:],
    )


def cit(root: Path, *argv: str) -> Callable[[], tuple[bool, str]]:
    def run() -> tuple[bool, str]:
        code, out = run_captured(root, list(argv))
        return code == 0, "" if code == 0 else out

    return run


def setup(action: Callable[[], object]) -> Callable[[], tuple[bool, str]]:
    def run() -> tuple[bool, str]:
        result = action()
        return True, json.dumps(asdict(result)) if result is not None else ""

    return run


def largest_text(root: Path) -> str:
    texts = [
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix != ".bin" and DIR not in p.parts
    ]
    return str(max(texts, key=lambda p: p.stat().st_size).relative_to(root))


def generate_all(scenario: Scenario, root: Path, emit: Emit) -> TreeStats:
    found = [generate(shape, root / shape.name) for shape in scenario.shapes]
    total = TreeStats(
        files=sum(f.files for f in found),
        text_files=sum(f.text_files for f in found),
        binary_files=sum(f.binary_files for f in found),
        bytes=sum(f.bytes for f in found),
        largest=max(f.largest for f in found),
        folders=sum(f.folders for f in found),
    )
    emit({"tree": asdict(total)})
    return total


def plan(scenario: Scenario, root: Path, clone: Path, seed: int):
    """The scenario's steps after generating: (op, kind, action)."""
    m = scenario.mutation

    def edits(tag: str):
        return setup(lambda: mutate(root, seed, m, tag=tag, exclude=(DIR,)))

    return [
        ("init", "cit", cit(root, "init")),
        ("add all", "cit", cit(root, "add", ".")),
        ("commit initial", "cit", cit(root, "commit", "-m", "initial")),
        ("tag", "cit", cit(root, "tag", "base")),
        ("status clean", "cit", cit(root, "status")),
        ("log", "cit", cit(root, "log", "--oneline")),
        ("mutate", "setup", edits("e1")),
        ("status dirty", "cit", cit(root, "status")),
        ("diff", "cit", cit(root, "diff")),
        ("add changes", "cit", cit(root, "add", ".")),
        ("commit changes", "cit", cit(root, "commit", "-m", "edit 1")),
        ("checkout -b side", "cit", cit(root, "checkout", "-b", "side")),
        ("mutate side", "setup", edits("side")),
        ("commit side", "cit", cit(root, "commit", "-am", "side")),
        ("checkout main", "cit", cit(root, "checkout", "main")),
        ("mutate main", "setup", edits("main")),
        ("add main", "cit", cit(root, "add", ".")),
        ("commit main", "cit", cit(root, "commit", "-m", "main")),
        ("merge side", "cit", cit(root, "merge", "side")),
        ("verify", "cit", cit(root, "verify")),
        ("blame largest", "cit", lambda: cit(root, "blame", largest_text(root))()),
        ("squash", "cit", cit(root, "squash", "base")),
        ("undo squash", "cit", cit(root, "undo")),
        ("clone", "cit", cit(root.parent, "clone", str(root), str(clone))),
        ("journal", "cit", cit(root, "journal")),
    ]


def peak_rss() -> Bytes:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * KB  # Linux: KB


def disk_usage(path: Path) -> Bytes:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def run_scenario(scenario: Scenario, workdir: Path, seed: int, emit: Emit) -> None:
    """Runs a scenario in `workdir`, emitting each result as it happens."""
    root, clone = workdir / "repo", workdir / "clone"
    root.mkdir(parents=True)
    step = timed(
        "generate", "setup", lambda: (bool(generate_all(scenario, root, emit)), "")
    )
    emit({"step": asdict(step)})
    for op, kind, action in plan(scenario, root, clone, seed):
        step = timed(op, kind, action)
        emit({"step": asdict(step)})
    emit({"repo_bytes": disk_usage(root / DIR), "peak_rss": peak_rss()})


def worker(scenario: Scenario, workdir: str, seed: int, results: str) -> None:
    """The scenario's process: writes one JSON line per result."""
    with open(results, "a") as out:

        def emit(record: dict) -> None:
            out.write(json.dumps(record) + "\n")
            out.flush()

        run_scenario(scenario, Path(workdir), seed, emit)


# ===================================================================
# Running everything
# ===================================================================


@dataclass
class ScenarioResult:
    name: str
    status: str  # "ok", "failed" (a step failed), "timeout", or "crashed"
    seconds: float
    shapes: list[dict]
    tree: dict = field(default_factory=dict)
    steps: list[dict] = field(default_factory=list)
    repo_bytes: Bytes | None = None
    peak_rss: Bytes | None = None


def collect(lines: Iterable[str], result: ScenarioResult) -> ScenarioResult:
    for line in lines:
        record = json.loads(line)
        if "step" in record:
            result.steps.append(record["step"])
        result.tree = record.get("tree", result.tree)
        result.repo_bytes = record.get("repo_bytes", result.repo_bytes)
        result.peak_rss = record.get("peak_rss", result.peak_rss)
    return result


def run_isolated(
    scenario: Scenario, seed: int, timeout: float, keep: Path | None
) -> ScenarioResult:
    """Runs a scenario in its own process and temporary directory."""
    base = Path(tempfile.mkdtemp(prefix=f"cit-bench-{scenario.name}-"))
    results = base / "results.jsonl"
    results.touch()
    process = multiprocessing.get_context("spawn").Process(
        target=worker, args=(scenario, str(base / "work"), seed, str(results))
    )
    start = time.perf_counter()
    process.start()
    process.join(timeout)
    status = "ok"
    if process.is_alive():
        process.terminate()
        process.join()
        status = "timeout"
    elif process.exitcode != 0:
        status = "crashed"
    result = collect(
        results.read_text().splitlines(),
        ScenarioResult(
            scenario.name,
            status,
            round(time.perf_counter() - start, 3),
            [asdict(s) for s in scenario.shapes],
        ),
    )
    if status == "ok" and not all(s["ok"] for s in result.steps):
        result.status = "failed"
    if keep:
        shutil.move(str(base), keep / scenario.name)
    else:
        shutil.rmtree(base, ignore_errors=True)
    return result


def source_state() -> dict:
    """The code being measured: its commit, branch, and whether src has
    uncommitted changes, from whichever repository holds the project."""
    try:
        repo = find_source_control(PROJECT)
        src = (PROJECT / "src").resolve().relative_to(repo.root).as_posix()
        return {
            "commit": repo.head_commit() or "",
            "branch": repo.current_branch() or "",
            "dirty": repo.is_dirty([src]),
        }
    except SourceControlError:
        return {"commit": "", "branch": "", "dirty": False}


def machine() -> dict:
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpus": os.cpu_count(),
        "python": platform.python_version(),
        "load": os.getloadavg()[0] if hasattr(os, "getloadavg") else None,
    }


# ===================================================================
# Reports
# ===================================================================


def markdown(report: dict) -> str:
    s = report["settings"]
    lines = [
        f"# cit performance: {report['label']}",
        "",
        f"- created: {report['created']}",
        f"- source: {report['source']['branch']} {report['source']['commit'][:12]}"
        + (" (src modified)" if report["source"]["dirty"] else ""),
        (
            f"- machine: {report['machine']['platform']}, "
            f"{report['machine']['cpus']} cpus, python {report['machine']['python']}, "
            f"load {report['machine']['load']:.1f}"
            if report["machine"]["load"] is not None
            else ""
        ),
        f"- settings: preset {s['preset']}, files {s['files']}, "
        f"large {show_size(s['large'])}, seed {s['seed']}",
        "",
    ]
    for r in report["scenarios"]:
        tree = r["tree"]
        lines += [
            f"## {r['name']} ({r['status']}, {r['seconds']:.1f}s)",
            "",
            f"{tree.get('files', '?')} files ({tree.get('binary_files', '?')} binary), "
            f"{show_size(tree.get('bytes', 0))}, largest "
            f"{show_size(tree.get('largest', 0))}; repository "
            f"{show_size(r['repo_bytes'] or 0)}, peak memory "
            f"{show_size(r['peak_rss'] or 0)}",
            "",
            "| step | seconds | cpu | |",
            "|---|---:|---:|---|",
        ]
        for step in r["steps"]:
            mark = "" if step["ok"] else "FAILED " + step["detail"].splitlines()[-1:][0]
            name = step["op"] if step["kind"] == "cit" else f"_{step['op']}_"
            lines.append(
                f"| {name} | {step['seconds']:.3f} | {step['cpu']:.3f} | {mark} |"
            )
        lines.append("")
    return "\n".join(line for line in lines if line is not None) + "\n"


def write_report(report: dict, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    stamp = report["created"].replace(":", "").replace("-", "")[:15]
    stem = out / f"{stamp}_{report['label']}"
    json_path, md_path = stem.with_suffix(".json"), stem.with_suffix(".md")
    json_path.write_text(json.dumps(report, indent=2) + "\n")
    md_path.write_text(markdown(report))
    return json_path, md_path


def as_list(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def run(
    preset: str = "standard",
    *,
    only: str | Iterable[str] | None = None,
    files: int | None = None,
    large: Bytes | None = None,
    seed: int = 1,
    timeout: float = 1800,
    label: str = "run",
    out: Path = REPORTS,
    keep: Path | None = None,
    progress: Callable[[str], None] = print,
) -> tuple[dict, tuple[Path, Path]]:
    """Runs the benchmarks and writes the report.

    Args:
        preset: "tiny", "quick", "standard", or "full".
        only: A scenario name, or several, to run just those.
        files: Overrides the preset's file count.
        large: Overrides the preset's large-file size.
        seed: Generates different (but still repeatable) trees.
        timeout: Seconds a scenario may take before it's stopped.
        label: Names the report.
        out: Where reports go.
        keep: Keeps each scenario's repository under this folder.

    Returns:
        The report, and the paths of its JSON and Markdown files.
    """
    chosen = replace(
        PRESETS[preset],
        **{k: v for k, v in (("files", files), ("large", large)) if v is not None},
    )
    selected = [
        s for s in scenarios(chosen, seed) if not only or s.name in as_list(only)
    ]
    if not selected:
        raise SystemExit(f"no scenario named {only}; see --list")
    if keep:
        keep.mkdir(parents=True, exist_ok=True)
    results = []
    for scenario in selected:
        progress(f"{scenario.name} ...")
        result = run_isolated(scenario, seed, timeout, keep)
        cit_time = sum(s["seconds"] for s in result.steps if s["kind"] == "cit")
        progress(
            f"  {result.status}: {cit_time:.2f}s in cit, {result.seconds:.1f}s total"
        )
        results.append(asdict(result))
    report = {
        "label": label,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source_state(),
        "machine": machine(),
        "settings": {
            "preset": preset,
            "files": chosen.files,
            "large": chosen.large,
            "seed": seed,
            "timeout": timeout,
        },
        "scenarios": results,
    }
    return report, write_report(report, out)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Benchmark cit on generated trees.")
    parser.add_argument("--preset", choices=PRESETS, default="standard")
    parser.add_argument("--only", nargs="+", metavar="SCENARIO")
    parser.add_argument("--files", type=int, help="override the file count")
    parser.add_argument(
        "--large-size", type=parse_size, help="override the large-file size (500MB)"
    )
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=1800, help="per scenario")
    parser.add_argument("--label", default="run")
    parser.add_argument("--out", type=Path, default=REPORTS)
    parser.add_argument("--keep", type=Path, help="keep the repositories here")
    parser.add_argument("--list", action="store_true", help="list the scenarios")
    args = parser.parse_args(argv)
    if args.list:
        preset = PRESETS[args.preset]
        for s in scenarios(preset, args.seed):
            shapes = ", ".join(
                f"{sh.files} files {show_size(sh.sizes.low)}-{show_size(sh.sizes.high)}"
                for sh in s.shapes
            )
            print(f"{s.name:14} {shapes}")
        return
    _, (json_path, md_path) = run(
        args.preset,
        only=args.only,
        files=args.files,
        large=args.large_size,
        seed=args.seed,
        timeout=args.timeout,
        label=args.label,
        out=args.out,
        keep=args.keep,
    )
    print(f"report: {md_path}\n        {json_path}")


if __name__ == "__main__":
    main()
