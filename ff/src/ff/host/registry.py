"""Finding and loading a tool's commands: core, built-in, user, and project.

Commands come from four scopes, each able to replace the commands of the
ones before it (except core, which can't be replaced):

    core      the tool's own (`Tool.core`; ff: plugin)
    builtin   the tool's plugin modules (`Tool.builtin`; ff: ff.plugins)
    user      "plugins" in the user's config file: $TOOL_CONFIG (FF_CONFIG
              for ff), or $XDG_CONFIG_HOME/TOOL/config.json
              (~/.config/ff/config.json)
    project   "plugins" in the project's config (`Tool.project_plugins`;
              ff: the repository's .ff/config.json)

A "plugins" entry is a module name (`mytools.ff`), a .py file, or a
folder whose .py files are each a plugin (files starting with "_" are
skipped). Relative paths are relative to the config file's folder for the
user scope, and to the project's base for the project scope; "~" is
expanded.

A plugin that fails to load is reported, not fatal: the other commands
still work.

Loading is lazy: an index (see `index_path`) keeps each plugin file's
command names and help, keyed by the file's content, so the tool imports
only the plugin of the command it runs or completes. A plugin's COMMANDS
should therefore be the same each time it's imported. Listing the
plugins imports every one afresh and updates the index.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property, partial
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Literal

from .command import CliError, Command, as_list

if TYPE_CHECKING:
    from .tool import Tool

Scope = Literal["core", "builtin", "user", "project"]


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


class PluginError(Exception):
    """A command's plugin failed to load when the command was needed."""


Loader = Callable[[], Command]


@dataclass(frozen=True)
class Offer:
    """A command a source offers, not yet imported.

    Attributes:
        name: The command's name.
        help: Its one-line help.
        origin: The module name or file it comes from.
        loader: Imports the module and returns the command.
    """

    name: str
    help: str
    origin: str
    loader: Loader = field(compare=False, repr=False)


@dataclass(frozen=True)
class Loaded:
    """A command and where it came from. Its plugin is imported the first
    time `command` is used.

    Attributes:
        name: The command's name.
        help: Its one-line help.
        scope: The scope that gave it.
        origin: The module name or file it came from.
        replaces: The scope of the command it replaced, if any.
    """

    name: str
    help: str
    scope: Scope
    origin: str
    replaces: Scope | None = None
    loader: Loader = field(default=lambda: None, compare=False, repr=False)

    @cached_property
    def command(self) -> Command:
        """The command, importing its plugin.

        Raises:
            PluginError: If the plugin no longer loads, or no longer has
                this command.
        """
        try:
            return self.loader()
        except PluginError:
            raise
        except Exception as error:
            raise PluginError(
                f"{self.scope} plugin {self.origin}: {type(error).__name__}: {error}"
            ) from error


@dataclass(frozen=True)
class Registry:
    """Every command, by name, and what went wrong finding them."""

    commands: Mapping[str, Loaded] = field(default_factory=dict)
    problems: tuple[str, ...] = ()

    def get(self, name: str) -> Command | None:
        """The command called `name`, imported, or None.

        Raises:
            PluginError: If its plugin fails to load.
        """
        found = self.commands.get(name)
        return found.command if found else None


# ===================================================================
# Config files
# ===================================================================


def user_config_path(tool: Tool) -> Path:
    """$TOOL_CONFIG (FF_CONFIG), or TOOL/config.json in $XDG_CONFIG_HOME
    (~/.config)."""
    variable = f"{tool.name.upper()}_CONFIG"
    if os.environ.get(variable):
        return Path(os.environ[variable]).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / tool.name / "config.json"


def read_user_config(tool: Tool) -> dict[str, Any]:
    """The user's config; {} if there's none.

    Raises:
        ValueError: If it isn't valid JSON.
    """
    path = user_config_path(tool)
    return json.loads(path.read_text()) if path.is_file() else {}


def write_user_config(tool: Tool, config: Mapping[str, Any]) -> Path:
    path = user_config_path(tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n")
    return path


def specs(config: Mapping[str, Any]) -> list[str]:
    """The "plugins" entries of a config: one entry, or a list."""
    return as_list(config.get("plugins"))


def sources(tool: Tool, place: Any) -> tuple[list[Source], list[str]]:
    """The plugin sources of the user and the project (`place`, where the
    tool runs; None outside one), and any problem reading their configs."""
    found, problems = [], []
    try:
        user = read_user_config(tool)
        base = user_config_path(tool).parent
        found += [Source("user", s, base) for s in specs(user)]
    except (ValueError, OSError) as error:
        problems.append(f"user config {user_config_path(tool)}: {error}")
    if place is not None:
        base = tool.project_base(place)
        found += [Source("project", s, base) for s in specs(tool.project_config(place))]
    return found, problems


# ===================================================================
# Loading modules
# ===================================================================


def is_path(spec: str) -> bool:
    return "/" in spec or spec.endswith(".py") or spec.startswith(("~", "."))


Target = str | Path  # a module name, or a .py file


def targets(source: Source) -> list[Target]:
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
    hash = hashlib.sha1(str(path).encode()).hexdigest()[:10]
    name = f"plugin_{path.stem}_{hash}"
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


def load_module(target: Target) -> ModuleType:
    return (
        load_file(target)
        if isinstance(target, Path)
        else importlib.import_module(target)
    )


def commands_of(module: ModuleType, kind: type[Command] = Command) -> list[Command]:
    """A plugin module's COMMANDS, each a `kind` (the tool's command type).

    Raises:
        TypeError: If it has none, or they aren't that kind.
    """
    found = getattr(module, "COMMANDS", None)
    if found is None:
        raise TypeError("it has no COMMANDS list")
    found = [found] if isinstance(found, Command) else list(found)
    wrong = [c for c in found if not isinstance(c, kind)]
    if wrong:
        raise TypeError(
            f"COMMANDS holds something that isn't a {kind.__module__}.{kind.__name__}: {wrong[0]!r}"
        )
    return found


def command_named(target: Target, name: str, kind: type[Command] = Command) -> Command:
    """Imports `target` and returns its command `name`.

    Raises:
        PluginError: If it no longer has that command.
    """
    for command in commands_of(load_module(target), kind):
        if command.name == name:
            return command
    raise PluginError(f"plugin {target} no longer has the command {name!r}")


# ===================================================================
# The index: each plugin file's command names, so only used plugins load
# ===================================================================

Index = dict[str, dict[str, Any]]  # file -> {"sha1": ..., "commands": [[name, help]]}
Described = list[tuple[str, str]]  # (name, help) of each command


def index_path(tool: Tool) -> Path:
    """$TOOL_CACHE (FF_CACHE), or TOOL/plugins.json in $XDG_CACHE_HOME
    (~/.cache)."""
    variable = f"{tool.name.upper()}_CACHE"
    if os.environ.get(variable):
        return Path(os.environ[variable]).expanduser()
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / tool.name / "plugins.json"


def read_index(tool: Tool) -> Index:
    """The index; {} if it's missing or unreadable (it's only a cache)."""
    try:
        found = json.loads(index_path(tool).read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def write_index(tool: Tool, index: Index) -> None:
    """Saves the index, dropping files that are gone. Failing is fine."""
    kept = {f: e for f, e in index.items() if Path(f).is_file()}
    path = index_path(tool)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(kept, indent=1, sort_keys=True) + "\n")
        temp.replace(path)
    except OSError:
        pass


def file_of(target: Target) -> Path | None:
    """The source file of a plugin module, without importing it (a module
    name's parent packages are imported)."""
    if isinstance(target, Path):
        return target.resolve()
    try:
        spec = importlib.util.find_spec(target)
    except (ImportError, ValueError):
        return None
    origin = spec.origin if spec is not None else None
    return Path(origin) if origin and origin.endswith(".py") else None


def fingerprint(target: Target) -> tuple[str, str] | None:
    """(file, sha1 of its text) for a plugin module, or None if it has no
    .py file to look at."""
    path = file_of(target)
    if path is None:
        return None
    try:
        return str(path), hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return None


def describe(
    target: Target,
    index: Index,
    fresh: bool,
    kind: type[Command] = Command,
) -> tuple[Described, Index]:
    """The commands a plugin module offers, from the index when its file is
    unchanged, else by importing it. Returns them and any new index entry.

    Raises:
        Exception: Whatever importing a broken plugin raises.
    """
    key = fingerprint(target)
    hit = index.get(key[0]) if key else None
    if not fresh and hit and hit.get("sha1") == key[1]:
        return [tuple(pair) for pair in hit["commands"]], {}
    described = [(c.name, c.help) for c in commands_of(load_module(target), kind)]
    entry = {key[0]: {"sha1": key[1], "commands": described}} if key else {}
    return described, entry


@dataclass(frozen=True)
class Offered:
    """What one source gives."""

    offers: list[Offer]
    """Its commands, not yet imported."""
    problems: list[str]
    """What went wrong finding them."""
    index: Index
    """New index entries for files read afresh."""


def offers_of(
    source: Source, index: Index, fresh: bool = False, kind: type[Command] = Command
) -> Offered:
    """What a source offers, its problems, and new index entries."""
    offers, problems, found = [], [], {}
    try:
        listed = targets(source)
    except OSError as error:
        return Offered([], [f"{source.scope} plugin {source.spec}: {error}"], {})
    for target in listed:
        try:
            described, entry = describe(target, index, fresh, kind)
        except Exception as error:  # a broken plugin must not break the tool
            problems.append(
                f"{source.scope} plugin {target}: {type(error).__name__}: {error}"
            )
            continue
        found |= entry
        offers += [
            Offer(name, help, str(target), partial(command_named, target, name, kind))
            for name, help in described
        ]
    return Offered(offers, problems, found)


def load_source(
    source: Source, kind: type[Command] = Command
) -> tuple[list[Command], list[str]]:
    """Imports every command of a source now; and the problems."""
    offered = offers_of(source, {}, fresh=True, kind=kind)
    return [o.loader() for o in offered.offers], offered.problems


# ===================================================================
# The registry
# ===================================================================


def add_offers(
    registry: Registry,
    scope: Scope,
    offers: Iterable[Offer],
) -> Registry:
    """Adds commands; each replaces one of the same name unless that one
    is core."""
    found, problems = dict(registry.commands), list(registry.problems)
    for offer in offers:
        old = found.get(offer.name)
        if old is not None and old.scope == "core":
            problems.append(
                f"{scope} plugin {offer.origin}: can't replace the core "
                f"command {offer.name!r}"
            )
            continue
        replaces = old.scope if old is not None else None
        found[offer.name] = Loaded(
            offer.name, offer.help, scope, offer.origin, replaces, offer.loader
        )
    return Registry(found, tuple(problems))


def with_problems(registry: Registry, problems: Iterable[str]) -> Registry:
    return Registry(registry.commands, registry.problems + tuple(problems))


def core_offer(command: Command) -> Offer:
    return Offer(command.name, command.help, "core", lambda: command)


def load(tool: Tool, place: Any = None, fresh: bool = False) -> Registry:
    """Every command of `tool` available at `place` (its project, or None
    outside one).

    Plugins are only imported when a command is used, or when their file
    changed since the index last saw it.

    Args:
        tool: The tool.
        place: Where it runs, for its project plugins.
        fresh: Import every plugin, ignoring the index.
    """
    registry = add_offers(Registry(), "core", map(core_offer, tool.core))
    listed, problems = sources(tool, place)
    registry = with_problems(registry, problems)
    index = read_index(tool)
    changed: Index = {}
    for source in [Source("builtin", m) for m in tool.builtin] + listed:
        offered = offers_of(source, index, fresh, tool.command_type)
        changed |= offered.index
        registry = add_offers(registry, source.scope, offered.offers)
        registry = with_problems(registry, offered.problems)
    if changed:
        write_index(tool, {**index, **changed})
    return registry


# ===================================================================
# Managing the plugin lists: what a tool's `plugin` command does
# ===================================================================


def plugin_list(registry: Registry) -> dict:
    """Every command, its scope and origin, and the problems found."""
    commands = [
        {"name": name, "scope": loaded.scope, "origin": loaded.origin, "replaces": loaded.replaces}
        for name, loaded in registry.commands.items()
    ]
    return {"commands": commands, "problems": list(registry.problems)}


def stored_spec(spec: str, cwd: Path, base: Path) -> str:
    """A plugin entry as stored: a path relative to `base` when it's inside,
    otherwise absolute; a module name as given."""
    if not is_path(spec):
        return spec
    path = (cwd / Path(spec).expanduser()).resolve()
    try:
        return path.relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def edit_plugins(config: dict, spec: str, adding: bool, tool: str) -> dict:
    """The config with `spec` added to, or removed from, its "plugins".

    Raises:
        CliError: If it's already listed (adding), or isn't (removing).
    """
    listed = specs(config)
    if adding and spec in listed:
        raise CliError(f"{spec} is already listed")
    if not adding and spec not in listed:
        raise CliError(f"{spec} isn't listed (see {tool} plugin)")
    kept = [*listed, spec] if adding else [s for s in listed if s != spec]
    return {**config, "plugins": kept}


def check_plugin(source: Source, adding: bool, kind: type[Command] = Command) -> None:
    """Refuses to add a plugin that doesn't load.

    Raises:
        CliError: If it has problems, or no commands.
    """
    if not adding:
        return
    commands, problems = load_source(source, kind)
    if problems:
        raise CliError("not added: " + "; ".join(problems))
    if not commands:
        raise CliError(f"not added: {source.spec} has no commands")
