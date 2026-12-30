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

The rules (names, paths, the line format, configurations and their ids)
are the Rust core's (`fancy_core::domains`), the reference. The kinds a
layer registers, how they show, and how values are computed stay Python.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from typing import Any

from fancy_types.change import OrderKey, clock_order
from fancy_types import _core
from fancy_types.hashing import Hash
from fancy_types.lists import as_list
from fancy_types.value import Value

# region: kinds, domains and equations

Kind = str
"""What a domain is. Any word: the ones in KIND_RULES have rules, and any
other behaves like `meta` (a value, no path), so a plugin can use a new
kind without registering it."""


JSON = Any
"""A JSON value: a domain's value."""


def show_value(value: JSON) -> str:
    if isinstance(value, str):
        return value
    return _core.canonical_json(value).decode()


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
    def is_conflict(self) -> bool:
        return len(self.candidates) > 1


Configuration = tuple[Equation, ...]
"""Equations, one per domain, sorted by domain name."""


# endregion


# region: declarations: parsing, writing, checking


def check_domain_path(path: str) -> str:
    """Returns a normalized relative path ("." for the whole tree).

    Raises:
        DomainError: If it's absolute or leaves the work tree.
    """
    try:
        return _core.check_domain_path(path)
    except ValueError as error:
        raise DomainError(str(error)) from None


def check_domain(domain: Domain) -> Domain:
    """Returns `domain` if it's well formed, with its path normalized.

    A name or kind is a letter or digit, then letters, digits, or `._/-`.

    Raises:
        DomainError: If it isn't.
    """
    try:
        return Domain(*_core.check_domain(domain, KIND_RULES))
    except (ValueError, TypeError) as error:
        raise DomainError(str(error)) from None


def domain_line(domain: Domain) -> str:
    """A declaration as one line: the canonical JSON of its fields."""
    return _core.domain_line(domain)


def parse_domains(text: str, origin: str = "domains") -> list[Domain]:
    """Reads declarations, one JSON object per line (lines end at "\n").
    Blank lines are skipped. `origin` names where they came from, in errors.

    Raises:
        DomainError: If a line isn't a valid declaration.
    """
    try:
        found = _core.parse_domains(text, origin, KIND_RULES)
    except ValueError as error:
        raise DomainError(str(error)) from None
    return [Domain(*fields) for fields in found]


def dump_domains(domains: Iterable[Domain]) -> str:
    """Writes declarations, sorted, one per line."""
    return _core.dump_domains(list(domains))


def group_by_name(domains: Iterable[Domain]) -> dict[str, list[Domain]]:
    """Groups declarations by domain. More than one distinct declaration
    for a name means concurrent edits merged."""
    grouped: dict[str, list[Domain]] = {}
    for domain in domains:
        same = grouped.setdefault(domain.name, [])
        if domain not in same:
            same.append(domain)
    return grouped


# endregion


# region: editing declarations


def add(domains: list[Domain], domain: Domain) -> list[Domain]:
    """Declares a new domain.

    Raises:
        DomainError: If it's malformed or the name is taken.
    """
    domain = check_domain(domain)
    if domain.name in group_by_name(domains):
        raise DomainError(f"domain {domain.name!r} already exists")
    return [*domains, domain]


def assign(domains: list[Domain], name: str, value: JSON) -> list[Domain]:
    """Sets a domain's value, resolving any conflict over it.

    Raises:
        DomainError: If there's no such domain, or its kind has no value.
    """
    found = group_by_name(domains).get(name)
    if not found:
        raise DomainError(f"no domain {name!r}")
    chosen = check_domain(replace(found[0], value=value))
    return [d for d in domains if d.name != name] + [chosen]


def remove(domains: list[Domain], name: str) -> list[Domain]:
    """Removes a domain.

    Raises:
        DomainError: If there's no such domain.
    """
    if name not in group_by_name(domains):
        raise DomainError(f"no domain {name!r}")
    return [d for d in domains if d.name != name]


# endregion


# region: configurations


def configure(
    domains: Iterable[Domain],
    value_of: Callable[[Domain], JSON] | None = None,
) -> Configuration:
    """The equations the declarations give.

    Args:
        domains: The declarations.
        value_of: A domain's value; None for the declared one. A value can
            also be computed (the vcs hashes a folder's files).
    """
    compute = None if value_of is None else lambda t: value_of(Domain(*t))
    found = _core.configure(list(domains), compute)
    return tuple(
        Equation(name, kind, value, tuple(candidates))
        for name, kind, value, candidates in found
    )


def as_dict(configuration: Configuration) -> dict[str, JSON]:
    """The configuration as {domain: value}; a conflict as its candidates."""
    return {
        e.domain: list(e.candidates) if e.is_conflict else e.value
        for e in configuration
    }


def configuration_id(configuration: Configuration) -> Hash:
    """The configuration's content id: equal equations, equal ids."""
    return _core.configuration_id(configuration)


def equation_text(equation: Equation) -> str:
    """The equation as "domain=value", shown as its kind's rule says; a
    conflict lists every candidate."""
    values = equation.candidates if equation.is_conflict else (equation.value,)
    rule = KIND_RULES.get(equation.kind, KIND_RULES["meta"])
    shown = [rule.show(v) for v in values]
    return f"{equation.domain}={' | '.join(shown)}"


def described(
    configuration: Configuration, domains: Iterable[Domain]
) -> dict[str, dict[str, JSON]]:
    """The project as a dict: each domain's declaration and value."""
    declared = {name: found[0] for name, found in group_by_name(domains).items()}
    result = {}
    for e in configuration:
        spec = {k: v for k, v in asdict(declared[e.domain]).items() if v is not None}
        spec.pop("name")
        spec["value"] = list(e.candidates) if e.is_conflict else e.value
        if e.is_conflict:
            spec["conflict"] = True
        result[e.domain] = spec
    return result


def parse_declared_value(text: str) -> JSON:
    """Reads a value typed on the command line: JSON objects, lists,
    strings, true, false, and null are read as JSON; anything else,
    numbers included (versions like 1.2 aren't numbers), is a string."""
    return _core.parse_declared_value(text)


# endregion


# region: domains: declarations as a versioned value


def fields_of(domain: Domain) -> dict[str, JSON]:
    """A declaration as stored in Domains: its fields but the name."""
    return {k: v for k, v in asdict(domain).items() if v is not None and k != "name"}


class Domains(Value):
    """Declared domains as a Value: {name: fields}, versioned and synced.

    Example:
        >>> a, b = Domains(replica="a"), Domains(replica="b")
        >>> a.declare(Domain("numpy", "external", source="pypi", value="1.26.4"))
        >>> b.declare(Domain("docs", "meta", value="v2"))
        >>> a.sync_changes(b)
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
        fields = self._fields(name)
        return None if fields is None else Domain(name, **fields)

    def _fields(self, name: str) -> dict[str, JSON] | None:
        """One declaration's fields, read natively, or None."""
        return self.log.state_item(name) if self.log.has_state_key(name) else None

    def declare(self, domains: Domain | Iterable[Domain]) -> None:
        """Declares domains, or replaces their declarations. One that is
        already declared just so isn't written again.

        Raises:
            DomainError: If one is malformed (none are written then).
        """
        for domain in [check_domain(d) for d in as_list(domains)]:
            if self._fields(domain.name) != fields_of(domain):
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
        for name in as_list(names):
            if self.log.has_state_key(name):
                self.delete_in([name])

    def configuration(
        self, value_of: Callable[[Domain], JSON] | None = None
    ) -> Configuration:
        return configure(self.declared(), value_of)


# endregion
