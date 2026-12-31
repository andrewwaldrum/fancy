# pedigree: quality instances

Status: draft, for future work. Nothing here is built yet.

pedigree today gives every definition in some Python code a hash: its own
code as parsed, plus the pedigrees of everything it depends on. Tags
(`Tested.Unit`, `Dev.Good`) hold on those hashes while nothing under them
changes. This document takes that further: find the functional sections of
a codebase, in a given language, and give each a **quality instance**:

```
quality_instance = what_it_is + what_it_depends_on + purpose_fulfilled
```

Each of the three is a hash of its own, so they can be asked about apart:
the same code with a different purpose, or a different implementation of
the same purpose. The quality instance is the hash of the three together.

## Principles

- **A section is the unit.** A section is a piece of functional code: a
  module, class, function, method, or module-level value (pedigree's
  definitions today).
- **Languages are functions passed in.** The core of the tool knows
  nothing about any one language. A language is a small set of functions
  (below); Python is the first. A minimal language gives sections and
  their code; more effort adds bound names, comments and layout.
- **Every layer is hashed, and nothing is lost.** The functional form,
  names, commentary and layout are separate layers. Together they rebuild
  the source byte for byte.
- **The hashes are fancy_types recipes.** Each layer is a JSON value
  hashed under `fj1`, with its own kind. Nothing from today's `.pp` is kept
  or migrated; stores are made again.

## A language

```
sections_of(source)            -> [Section]        name, kind, span, members
functional_form_of(section)    -> JSON value       what_it_is, before hashing
bound_names_of(section)        -> [Name]           in binding order
uses_of(section)               -> [dotted name]    what it depends on, unresolved
commentary_of(section)         -> [Comment]        docstrings and comments
layout_of(section)             -> layout value     whitespace, quoting, parentheses
```

Only `sections_of`, `functional_form_of` and `uses_of` are required. The
rest default to nothing, and the round trip is checked only when all are
given.

- **Python:** `ast` for the tree, `tokenize` for comments (`ast` drops
  them), and libcst or tree-sitter for layout.
- **Later languages:** tree-sitter's grammars. These are a Rust library,
  so they fit beside fancy_core.

## what_it_is

The section's functional form: its syntax tree as a JSON value (node types
and fields). What is taken out:

- docstrings and comments, which go to the commentary layer;
- formatting, which goes to the layout layer;
- members, each replaced by a marker as pedigree does today (the container
  depends on them instead);
- **bound names**, each replaced by its position in binding order. Bound
  names are those the section binds itself: parameters, locals, loop,
  comprehension, `with` and `except` targets, nested definitions, and
  **private attributes on `self` and `cls`** (below). What each position is
  called goes to the names layer.

Two sections that differ only in what they call their bound names have the
same `what_it_is`.

What a section doesn't bind keeps its name, because the name is part of
what the code does: globals, imports, attributes of other objects, keyword
arguments, and string literals.

### Which `self` attributes are bound

Decided 2026-12-28, to revisit once it has been used: only a class's
**private** attributes are bound. An attribute `x` reached as `self.x` or
`cls.x` is private when all of these hold:

- the class itself defines it (a method, a class attribute, or an
  assignment to `self.x` in one of its methods);
- it isn't a protocol name (`__x__`);
- it isn't a field (a dataclass field, a `NamedTuple` field, or an entry
  in `__slots__`), since fields become keywords and `repr` text;
- no base class or subclass in the scanned code defines `x`, since
  overriding links the two by name;
- nothing outside the class uses `x`: no `obj.x` elsewhere that `link`
  resolves to this class, and no string `"x"` passed to `getattr`,
  `setattr`, `hasattr` or `delattr` in the class.

A private attribute is numbered at the class's level, in the order the
class binds it, so every method of the class uses the same position for it.
Everything else on `self` stays named. Python's leading underscore is a
hint, not a rule: `_x` used from outside stays named, and `x` used only
inside is bound.

What this costs:

- privacy depends on the whole scanned codebase, so adding an outside use
  of `x` moves the class's `what_it_is` (the name becomes part of what it
  is);
- dynamic uses `link` can't see (`getattr(obj, name)` with a computed
  name, or code outside the scan) are missed. A name that is only reached
  that way is treated as private.

## what_it_depends_on

The sections and packages it uses, resolved as `link` resolves them today,
each by its **pedigree**:

```
pedigree           = H(what_it_is, what_it_depends_on)
what_it_depends_on = H(sorted pedigrees of what it uses; packages by release)
```

That makes it transitive: a change anywhere beneath moves it. Names are not
hashed here, only versions, so code that only moves keeps its hash, as
today. Sections in a cycle share a component hash (`component_hash`).

It uses dependencies' pedigrees, not their quality instances. Tests depend
on the code they test, and a test is evidence of that code's purpose, so
quality instances that depended on each other would make a cycle. Whether
a dependency's quality should flow up as well, and how, is an open
question.

## purpose_fulfilled

What the section is for, and the evidence that it does it:

```
purpose_fulfilled = H(purpose, evidence)
purpose   = what it is meant to do, as stated
evidence  = sorted [(check's pedigree, outcome)]
```

- **purpose**, a proposal: a stated intent. It could be a docstring's
  first line, an explicit declaration (a tag, a requirement id), or a
  workbook cell. What counts is an open question.
- **evidence:** the checks that bear on it, each by its pedigree with its
  outcome. Checks include the tests that reach it (the pytest plugin's
  passing or failing tests), and tags people set (`Dev.Good`).

Evidence changes over time, so `purpose_fulfilled` does too. A quality
instance therefore names this code, on these dependencies, with this
purpose shown fulfilled by these checks. Tags as pedigree has them today
become a kind of evidence.

## Layers and the round trip

| layer | holds | part of the quality instance |
|-------|-------|------------------------------|
| functional form | the tree, names by position | yes (`what_it_is`) |
| names | what each position is called | no |
| commentary | docstrings and comments, each anchored to a node | no (a stated purpose may come from it) |
| layout | formatting | no |

Each comment is a record: its text, its span, the section and node it
belongs to, and whether it sits before, after or on the same line. The
four layers rebuild the original text exactly. That's the test of a
language: every file in fancy comes back byte for byte.

## Kinds

Under recipe `fj1`: `section.form`, `section.names`, `section.commentary`,
`section.layout`, `section.depends`, `section.purpose`, `pedigree`,
`quality_instance`. They're listed in fancy_types' `docs/recipes.md` when
built.

## Plan

1. Python's functional form and bound names. Done when edits that only
   rename keep `what_it_is`, and other edits move it.
2. Commentary and layout layers. Done when the round trip rebuilds every
   file in fancy byte for byte.
3. `what_it_depends_on` and pedigree on the new hashes, with link as it is.
4. `purpose_fulfilled`: evidence from the pytest plugin and tags; a first
   kind of stated purpose.
5. Commands: `pedigree quality list | show | diff`.
6. A second language through tree-sitter.

Step 1 needs only fancy_types' recipes (phase 0, done).

## Open questions

1. **Purpose:** what states it? Docstrings, explicit declarations, test
   names, workbook cells?
2. **Evidence:** only pass and fail, or also when, by whom, and on which
   platform?
3. **`self` attributes:** only private ones are bound (see above); to
   revisit once used.
4. **Granularity:** are blocks inside a long function sections of their
   own?
5. **Quality flowing up:** should a section's quality reflect its
   dependencies' purpose fulfilled, beyond their code?
