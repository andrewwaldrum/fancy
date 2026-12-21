"""A pytest plugin: each test that passes tags Tested.Unit on itself and
everything it reaches, at the pedigree the code has while it runs.

    pytest -p conflux.pedigree.pytest_plugin --pedigree
    pytest --pedigree -k sync          (installed: it loads itself)

At the start it records the paths in the `pedigree_paths` ini option
(default: the folder pytest runs from) into the store, as `pedigree
record` does. At the end it adds events:

    passed   the test, and all it reaches: the tag, set
    failed   the test, and all it reaches: the tag, cleared

A definition reached by both a passing and a failing test is cleared:
something under it fails. One reached by no test that ran is left alone,
so `-k` runs only change what they ran. What a test reaches is what it
names, followed through every pin; code a test only gets to at run time
(through a fixture, say) is reached only if something it names leads
there.
"""

from __future__ import annotations

import getpass
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from . import store as st
from . import vcs
from .scan import scan
from .state import Pedigree, closure, observe
from .trees import module_name, on_disk

TAG = "Tested.Unit"
PARAMETERS = re.compile(r"\[.*\]$")


@dataclass
class Run:
    """What one pytest session recorded and saw."""

    pp: Path
    tag: str
    pedigree: Pedigree
    passed: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    unknown: set[str] = field(default_factory=set)
    """Test ids that name no recorded definition."""
    summary: list[str] = field(default_factory=list)


def pytest_addoption(parser) -> None:
    group = parser.getgroup("pedigree")
    group.addoption(
        "--pedigree",
        action="store_true",
        help=f"tag what passing tests reach {TAG} (clear it for failing ones)",
    )
    group.addoption("--pedigree-tag", default=TAG, help=f"the tag (default {TAG})")
    group.addoption("--pedigree-pp", type=Path, help="the store (default: as pedigree)")
    parser.addini("pedigree_paths", "paths to record (default: .)", type="args")


def name_of_test(path: Path, nodeid: str) -> str:
    """The definition a test is: its module's name, then the classes and
    function in the node id, parameters dropped."""
    parts = [PARAMETERS.sub("", p) for p in nodeid.split("::")[1:]]
    return ".".join([module_name(path.resolve(), on_disk), *parts])


def pytest_configure(config) -> None:
    if not config.getoption("pedigree"):
        return
    root = Path(str(config.rootpath))
    pp = config.getoption("pedigree_pp") or st.chosen(os.environ, root)
    paths = [str(root / p) for p in config.getini("pedigree_paths")] or [str(root)]
    pedigree = st.load(pp)
    observe(pedigree, scan([os.path.relpath(p) for p in paths]))
    st.save(pp, pedigree)
    config._pedigree = Run(pp, st.check_tag(config.getoption("pedigree_tag")), pedigree)


def see(run: Run, name: str, nodeid: str, report) -> None:
    """Notes one phase of a test: any failing phase fails it; it passes
    when its call passes and nothing failed."""
    if name not in run.pedigree.nodes:
        run.unknown.add(nodeid)
    elif report.failed:
        run.failed.add(name)
        run.passed.discard(name)
    elif report.when == "call" and report.passed and name not in run.failed:
        run.passed.add(name)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    run = getattr(item.config, "_pedigree", None)
    if run is not None:
        name = name_of_test(Path(str(item.path)), item.nodeid)
        see(run, name, item.nodeid, outcome.get_result())


def reached(run: Run, names: Iterable[str]) -> set[str]:
    return closure(run.pedigree, names)


def digests_of(run: Run, names: Iterable[str]) -> set[str]:
    return {run.pedigree.nodes[n].digest for n in names}


def pytest_sessionfinish(session) -> None:
    run = getattr(session.config, "_pedigree", None)
    if run is None:
        return
    failing = reached(run, run.failed)
    passing = reached(run, run.passed) - failing
    stamp = {"author": getpass.getuser(), "time": int(time.time())}
    note = f"pytest: {len(run.passed)} passed, {len(run.failed)} failed"
    on = st.add_event(
        run.pp, digests_of(run, passing), st.Event(run.tag, True, note=note, **stamp)
    )
    off = st.add_event(
        run.pp, digests_of(run, failing), st.Event(run.tag, False, note=note, **stamp)
    )
    vcs.commit(run.pp, f"pytest: {run.tag} on {on}, off {off}", **stamp)
    run.summary = [
        f"{run.tag}: set on {on} pedigrees ({len(passing)} definitions, "
        f"{len(run.passed)} tests passed)",
        f"{run.tag}: cleared on {off} pedigrees ({len(failing)} definitions, "
        f"{len(run.failed)} tests failed)",
        f"store: {run.pp}",
    ]
    if run.unknown:
        run.summary.append(f"{len(run.unknown)} tests named no recorded definition")


def pytest_terminal_summary(terminalreporter, config) -> None:
    run = getattr(config, "_pedigree", None)
    if run is not None and run.summary:
        terminalreporter.section("pedigree")
        for line in run.summary:
            terminalreporter.write_line(line)
