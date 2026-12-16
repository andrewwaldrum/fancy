"""Finding and loading the commands: core, built-in, user, and project.

Commands come from four scopes, each able to replace the commands of the
ones before it (except core, which can't be replaced):

    core      cli.py: init, clone, journal, undo, serve, plugin, completion
    builtin   the modules in conflux.vcs.plugins
    user      "plugins" in the user's config file: $CIT_CONFIG, or
              $XDG_CONFIG_HOME/cit/config.json (~/.config/cit/config.json)
    project   "plugins" in the repository's .cc/config.json

A "plugins" entry is a module name (`mytools.cit`), a .py file, or a
folder whose .py files are each a plugin (files starting with "_" are
skipped). Relative paths are relative to the config file's folder for the
user scope, and to the work tree for the project scope; "~" is expanded.

A plugin that fails to load is reported, not fatal: the other commands
still work.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from .plugin import Command, as_list
from .repo import Repo, read_config

Scope = Literal["core", "builtin", "user", "project"]

BUILTIN = tuple(
    f"conflux.vcs.plugins.{name}"
    for name in (
        "basic",
        "branches",
        "remotes",
        "inspect",
        "blame",
        "squash",
        "domains",
    )
)


@dataclass(frozen=True)
class Source:
    """Where plugins are listed.

    Attributes:
        scope: Which scope lists it.
        spec: The entry as written.
        base: The folder relative paths are relative to.
    """

    scope: Scope
    spec: str
    base: Path | None = None


@dataclass(frozen=True)
class Loaded:
    """A command and where it came from.

    Attributes:
        command: The command.
        scope: The scope that gave it.
        origin: The module name or file it came from.
        replaces: The scope of the command it replaced, if any.
    """

    command: Command
    scope: Scope
    origin: str
    replaces: Scope | None = None


@dataclass(frozen=True)
class Registry:
    """Every command, by name, and what went wrong loading them."""

    commands: Mapping[str, Loaded] = field(default_factory=dict)
    problems: tuple[str, ...] = ()

    def get(self, name: str) -> Command | None:
        found = self.commands.get(name)
        return found.command if found else None


# ===================================================================
# Config files
# ===================================================================


def user_config_path() -> Path:
    if os.environ.get("CIT_CONFIG"):
        return Path(os.environ["CIT_CONFIG"]).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "cit" / "config.json"


def read_user_config() -> dict[str, Any]:
    """The user's config; {} if there's none.

    Raises:
        ValueError: If it isn't valid JSON.
    """
    path = user_config_path()
    return json.loads(path.read_text()) if path.is_file() else {}


def write_user_config(config: Mapping[str, Any]) -> Path:
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n")
    return path


def specs(config: Mapping[str, Any]) -> list[str]:
    """The "plugins" entries of a config: one entry, or a list."""
    return as_list(config.get("plugins"))


def sources(repo: Repo | None) -> tuple[list[Source], list[str]]:
    """The plugin sources of the user and the repository, and any problem
    reading their configs."""
    found, problems = [], []
    try:
        user = read_user_config()
        base = user_config_path().parent
        found += [Source("user", s, base) for s in specs(user)]
    except (ValueError, OSError) as error:
        problems.append(f"user config {user_config_path()}: {error}")
    if repo is not None:
        found += [Source("project", s, repo.root) for s in specs(read_config(repo))]
    return found, problems


# ===================================================================
# Loading modules
# ===================================================================


def is_path(spec: str) -> bool:
    return "/" in spec or spec.endswith(".py") or spec.startswith(("~", "."))


def targets(source: Source) -> list[str | Path]:
    """The modules a source names: a module name, or .py files."""
    if not is_path(source.spec):
        return [source.spec]
    path = Path(source.spec).expanduser()
    if not path.is_absolute() and source.base is not None:
        path = source.base / path
    if path.is_dir():
        return sorted(p for p in path.glob("*.py") if not p.name.startswith("_"))
    if not path.is_file():
        raise FileNotFoundError(f"no such plugin file or folder: {path}")
    return [path]


def load_file(path: Path) -> ModuleType:
    """Imports a .py file as a module (once per file)."""
    path = path.resolve()
    digest = hashlib.sha1(str(path).encode()).hexdigest()[:10]
    name = f"cit_plugin_{path.stem}_{digest}"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"can't load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def load_module(target: str | Path) -> ModuleType:
    return (
        load_file(target)
        if isinstance(target, Path)
        else importlib.import_module(target)
    )


def commands_of(module: ModuleType) -> list[Command]:
    """A plugin module's COMMANDS.

    Raises:
        TypeError: If it has none, or they aren't Commands.
    """
    found = getattr(module, "COMMANDS", None)
    if found is None:
        raise TypeError("it has no COMMANDS list")
    found = [found] if isinstance(found, Command) else list(found)
    wrong = [c for c in found if not isinstance(c, Command)]
    if wrong:
        raise TypeError(f"COMMANDS holds something that isn't a Command: {wrong[0]!r}")
    return found


def load_source(source: Source) -> tuple[list[tuple[Command, str]], list[str]]:
    """The commands a source gives, each with its origin, and problems."""
    commands, problems = [], []
    try:
        listed = targets(source)
    except OSError as error:
        return [], [f"{source.scope} plugin {source.spec}: {error}"]
    for target in listed:
        try:
            commands += [(c, str(target)) for c in commands_of(load_module(target))]
        except Exception as error:  # a broken plugin must not break cit
            problems.append(
                f"{source.scope} plugin {target}: {type(error).__name__}: {error}"
            )
    return commands, problems


# ===================================================================
# The registry
# ===================================================================


def add_commands(
    registry: Registry, scope: Scope, commands: Iterable[tuple[Command, str]]
) -> Registry:
    """Adds commands; each replaces one of the same name unless that one
    is core."""
    found, problems = dict(registry.commands), list(registry.problems)
    for command, origin in commands:
        old = found.get(command.name)
        if old is not None and old.scope == "core":
            problems.append(
                f"{scope} plugin {origin}: can't replace the core command {command.name!r}"
            )
            continue
        replaces = old.scope if old is not None else None
        found[command.name] = Loaded(command, scope, origin, replaces)
    return Registry(found, tuple(problems))


def with_problems(registry: Registry, problems: Iterable[str]) -> Registry:
    return Registry(registry.commands, registry.problems + tuple(problems))


def load(repo: Repo | None, core: Iterable[Command] = ()) -> Registry:
    """Every command available in `repo` (or outside any repository)."""
    registry = add_commands(Registry(), "core", [(c, "core") for c in core])
    listed, problems = sources(repo)
    registry = with_problems(registry, problems)
    for source in [Source("builtin", m) for m in BUILTIN] + listed:
        commands, problems = load_source(source)
        registry = with_problems(
            add_commands(registry, source.scope, commands), problems
        )
    return registry
