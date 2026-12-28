"""Domains: a whole described as a set of named parts and their values.

A domain is one part: a pinned dependency, a function's source, project
metadata; a layer above adds its own kinds (the vcs: folders of files).
Its kind says what it is, and its value says which version of it: a hash,
a release number, any JSON. Kinds are open words: the ones in KIND_RULES
have rules, and any other behaves like `meta` (a value, and optionally a
path).

An equation assigns a domain its value ("numpy=1.26.4"), and a
configuration is the equations for every domain at once. A configuration
is content-addressed: the same equations always have the same id.

Two ways to hold declarations:

    a list of Domain     plain data, edited by the pure functions here
                         (add, assign, remove). The vcs keeps these in a
                         tracked file, merged line by line; two values for
                         one domain are a conflict that `configure` reports.
    Domains              a Value, so declarations are versioned and sync
                         between replicas. Each domain is its own edit:
                         concurrent edits to different domains both land,
                         and to the same domain, the later one wins.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import PurePosixPath
from typing import Any

from fancy_types.change import OrderKey, clock_order
from fancy_types.hashing import Hash, canonical, object_id
from fancy_types.lists import as_list
from fancy_types.value import Value

Kind = str
"""What a domain is. Any word: the ones in KIND_RULES have rules, and any
other behaves like `meta` (a value, no path), so a plugin can use a new
kind without registering it."""


JSON = Any
"""A JSON value: a domain's value."""


def show_value(value: JSON) -> str:
    if isinstance(value, str):
        return value
    return canonical(value).decode()


@dataclass(frozen=True)
class KindRule:
    """What a kind of domain allows."""

    path: bool
    """It's a place in the whole, and needs a path."""
    valued: bool
    """It's assigned a value; otherwise it has none (or one computed)."""
    help: str
    show: Callable[[JSON], str] = show_value
    """How an equation shows its value."""


KIND_RULES: dict[Kind, KindRule] = {
    "external": KindRule(False, True, "a dependency; value: its version"),
    "meta": KindRule(False, True, "anything else; value: any JSON"),
}
"""The kinds with rules. A layer above adds its own with `register_kind`
(the vcs adds folders, submodules, and stores)."""


def register_kind(kind: Kind, rule: KindRule) -> None:
    """Gives a kind its rules."""
    KIND_RULES[kind] = rule


def rule_of(kind: Kind) -> KindRule:
    """A kind's rules; an unknown kind's are `meta`'s."""
    return KIND_RULES.get(kind, KIND_RULES["meta"])


JSON = Any
"""A JSON value: a domain's value."""

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")


class DomainError(ValueError):
    """A declaration or an edit to the declarations is invalid."""


@dataclass(frozen=True)
class Domain:
    """One declared domain.

    Attributes:
        name: The domain's name, as used in equations.
        kind: What it is: one of KIND_RULES, or any other word.
        path: Where it is, relative to the root of the whole.
        source: Where it comes from ("pypi", a URL, a file and line).
        value: The assigned value. Folders have none: theirs is computed.
    """

    name: str
    kind: Kind
    path: str | None = None
    source: str | None = None
    value: JSON = None


@dataclass(frozen=True)
class Equation:
    """A domain and its value in one configuration.

    Attributes:
        domain: The domain's name.
        kind: The domain's kind.
        value: Its value; for a conflict, the first of the candidates.
        candidates: Every value declared, when more than one was.
    """

    domain: str
    kind: Kind
    value: JSON
    candidates: tuple[JSON, ...] = ()

    @property
    def conflict(self) -> bool:
        return len(self.candidates) > 1


Configuration = tuple[Equation, ...]
"""Equations, one per domain, sorted by domain name."""


# ===================================================================
# Declarations: parsing, writing, checking
# ===================================================================


def check_path(path: str) -> str:
    """Returns a normalized relative path ("." for the whole tree).

    Raises:
        DomainError: If it's absolute or leaves the work tree.
    """
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts:
        raise DomainError(f"path must be inside the work tree: {path!r}")
    return pure.as_posix()


def check(domain: Domain) -> Domain:
    """Returns `domain` if it's well formed, with its path normalized.

    Raises:
        DomainError: If it isn't.
    """
    if not NAME.match(domain.name):
        raise DomainError(f"invalid domain name: {domain.name!r}")
    if not NAME.match(domain.kind):
        raise DomainError(f"invalid kind: {domain.kind!r}")
    rule = rule_of(domain.kind)
    if rule.path and not domain.path:
        raise DomainError(f"a {domain.kind} domain needs a path")
    if not rule.path and domain.path and domain.kind in KIND_RULES:
        raise DomainError(f"a {domain.kind} domain has no path")
    if not rule.valued and domain.value is not None:
        raise DomainError(f"a {domain.kind} domain has no value to set")
    return replace(domain, path=check_path(domain.path)) if domain.path else domain


def to_line(domain: Domain) -> str:
    fields = {k: v for k, v in asdict(domain).items() if v is not None}
    return canonical(fields).decode()


def parse(text: str, origin: str = "domains") -> list[Domain]:
    """Reads declarations, one JSON object per line. Blank lines are skipped.
    `origin` names where they came from, in errors.

    Raises:
        DomainError: If a line isn't a valid declaration.
    """
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            fields = json.loads(line)
            found.append(check(Domain(**fields)))
        except (ValueError, TypeError) as error:
            raise DomainError(f"{origin} line {number}: {error}") from None
    return found


def dump(domains: Iterable[Domain]) -> str:
    """Writes declarations, sorted by name, one per line."""
    lines = sorted(to_line(d) for d in domains)
    return "".join(f"{line}\n" for line in lines)


def by_name(domains: Iterable[Domain]) -> dict[str, list[Domain]]:
    """Groups declarations by domain. More than one distinct declaration
    for a name means concurrent edits merged."""
    grouped: dict[str, list[Domain]] = {}
    for domain in domains:
        same = grouped.setdefault(domain.name, [])
        if domain not in same:
            same.append(domain)
    return grouped


# ===================================================================
# Editing declarations
# ===================================================================


def add(domains: list[Domain], domain: Domain) -> list[Domain]:
    """Declares a new domain.

    Raises:
        DomainError: If it's malformed or the name is taken.
    """
    domain = check(domain)
    if domain.name in by_name(domains):
        raise DomainError(f"domain {domain.name!r} already exists")
    return [*domains, domain]


def assign(domains: list[Domain], name: str, value: JSON) -> list[Domain]:
    """Sets a domain's value, resolving any conflict over it.

    Raises:
        DomainError: If there's no such domain, or its kind has no value.
    """
    found = by_name(domains).get(name)
    if not found:
        raise DomainError(f"no domain {name!r}")
    chosen = check(replace(found[0], value=value))
    return [d for d in domains if d.name != name] + [chosen]


def remove(domains: list[Domain], name: str) -> list[Domain]:
    """Removes a domain.

    Raises:
        DomainError: If there's no such domain.
    """
    if name not in by_name(domains):
        raise DomainError(f"no domain {name!r}")
    return [d for d in domains if d.name != name]


# ===================================================================
# Configurations
# ===================================================================


def declared_value(domain: Domain) -> JSON:
    """A domain's value as declared."""
    return domain.value


def configure(
    domains: Iterable[Domain],
    value_of: Callable[[Domain], JSON] = declared_value,
) -> Configuration:
    """The equations the declarations give.

    Args:
        domains: The declarations.
        value_of: A domain's value. Defaults to the declared one; a value
            can also be computed (the vcs hashes a folder's files).
    """
    equations = []
    for name, declared in sorted(by_name(domains).items()):
        values = []
        for domain in declared:
            value = value_of(domain)
            if value not in values:
                values.append(value)
        candidates = tuple(values) if len(values) > 1 else ()
        equations.append(Equation(name, declared[0].kind, values[0], candidates))
    return tuple(equations)


def as_dict(configuration: Configuration) -> dict[str, JSON]:
    """The configuration as {domain: value}; a conflict as its candidates."""
    return {
        e.domain: list(e.candidates) if e.conflict else e.value for e in configuration
    }


def configuration_id(configuration: Configuration) -> Hash:
    """The configuration's content id: equal equations, equal ids."""
    return object_id("configuration", canonical(as_dict(configuration)))


def equation_text(equation: Equation) -> str:
    """The equation as "domain=value", shown as its kind's rule says; a
    conflict lists every candidate."""
    values = equation.candidates if equation.conflict else (equation.value,)
    shown = [rule_of(equation.kind).show(v) for v in values]
    return f"{equation.domain}={' | '.join(shown)}"


def described(
    configuration: Configuration, domains: Iterable[Domain]
) -> dict[str, dict[str, JSON]]:
    """The project as a dict: each domain's declaration and value."""
    declared = {name: found[0] for name, found in by_name(domains).items()}
    result = {}
    for e in configuration:
        spec = {k: v for k, v in asdict(declared[e.domain]).items() if v is not None}
        spec.pop("name")
        spec["value"] = list(e.candidates) if e.conflict else e.value
        if e.conflict:
            spec["conflict"] = True
        result[e.domain] = spec
    return result


def parse_value(text: str) -> JSON:
    """Reads a value typed on the command line: JSON objects, lists,
    strings, true, false, and null are read as JSON; anything else,
    numbers included (versions like 1.2 aren't numbers), is a string."""
    if text[:1] in '{["' or text in ("true", "false", "null"):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def lookup(configuration: Configuration) -> Mapping[str, Equation]:
    return {e.domain: e for e in configuration}


# ===================================================================
# Domains: declarations as a versioned value
# ===================================================================


def fields_of(domain: Domain) -> dict[str, JSON]:
    """A declaration as stored in Domains: its fields but the name."""
    return {k: v for k, v in asdict(domain).items() if v is not None and k != "name"}


class Domains(Value):
    """Declared domains as a Value: {name: fields}, versioned and synced.

    Example:
        >>> a, b = Domains(replica="a"), Domains(replica="b")
        >>> a.declare(Domain("numpy", "external", source="pypi", value="1.26.4"))
        >>> b.declare(Domain("docs", "meta", value="v2"))
        >>> a.sync(b)
        >>> [d.name for d in b.declared()]
        ['docs', 'numpy']
        >>> as_dict(b.configuration())
        {'docs': 'v2', 'numpy': '1.26.4'}
    """

    def __init__(self, *, replica: str, order: OrderKey = clock_order):
        super().__init__({}, replica=replica, order=order)

    def declared(self) -> list[Domain]:
        """Every declaration, by name."""
        return [Domain(name, **fields) for name, fields in sorted(self.value.items())]

    def get(self, name: str) -> Domain | None:
        fields = self.value.get(name)
        return None if fields is None else Domain(name, **fields)

    def declare(self, domains: Domain | Iterable[Domain]) -> None:
        """Declares domains, or replaces their declarations. One that is
        already declared just so isn't written again.

        Raises:
            DomainError: If one is malformed (none are written then).
        """
        domains = [check(d) for d in as_list(domains)]
        held = dict(self._current())  # kept across writes: the log edits in place
        for domain in domains:
            if held.get(domain.name) != fields_of(domain):
                self.set_in([domain.name], fields_of(domain))

    def assign(self, name: str, value: JSON) -> None:
        """Sets one domain's value.

        Raises:
            DomainError: If there's no such domain, or its kind has no value.
        """
        domain = self.get(name)
        if domain is None:
            raise DomainError(f"no domain {name!r}")
        self.declare(replace(domain, value=value))

    def remove(self, names: str | Iterable[str]) -> None:
        """Removes domains; names not declared are skipped."""
        held = dict(self._current())  # kept across writes: the log edits in place
        for name in as_list(names):
            if name in held:
                self.delete_in([name])

    def configuration(
        self, value_of: Callable[[Domain], JSON] = declared_value
    ) -> Configuration:
        return configure(self.declared(), value_of)
