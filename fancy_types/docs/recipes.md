# Recipes

What every fancy_types hash is taken of. The Rust core
(`crates/fancy_core/src/recipe.rs`) is the reference; `corpus/recipes.jsonl`
pins it case by case. A recipe never changes once released: to hash
differently, add a recipe.

## Digests

```
digest = BLAKE3( recipe ‖ 0x00 ‖ kind ‖ 0x00 ‖ body )
written  <recipe>:<64 lower-case hex digits>
```

- `recipe` is the recipe's name in ASCII (`fj1`, `fb1`).
- `kind` is any non-empty UTF-8 text without NUL. It says what the body is,
  so equal bytes of two kinds have two digests.
- The written form is the only accepted form: no upper case, no other
  length, no unknown recipe.

## `fj1`: a JSON value

The body is the value's canonical JSON:

- `serde_json`'s compact output: no whitespace, `,` and `:` as separators;
- map keys sorted by their UTF-8 bytes; each key once;
- integers that fit `i64` or `u64` written as integers;
- other numbers as `f64`, written as `serde_json` writes them: the
  shortest text that reads back to the same double, with a `.0` on whole
  numbers (`1.0`, `100.0`); plain digits from 1e-5 up to but not
  including 1e16, and outside that an exponent (`1e+16`, `1e-6`,
  `1.5e+300`);
- strings as UTF-8, escaping only `"`, `\`, and U+0000–U+001F (as `\n`,
  `\t`, `\r`, `\b`, `\f`, or `\u00XX`). Everything else, `/`, U+007F,
  U+2028 and all non-ASCII included, is written as itself;
- at most 127 lists and maps deep (`MAX_DEPTH`).

So `1`, `1.0` and `true` are three different values, and so are `0.0` and
`-0.0`.

### Values with no canonical form

Refused, never coerced: NaN and the infinities; integers outside
`i64`/`u64` when they come from Python; map keys that aren't strings; lone
surrogates; nesting past 127.

### Reading JSON text

JSON text is read the way `serde_json` reads it (with `float_roundtrip`),
then encoded as above:

| text | canonical |
|------|-----------|
| `-0` | `-0.0` (a float) |
| `18446744073709551616` (past `u64`) | `1.8446744073709552e+19` (a float) |
| `1e-400` | `0.0` |
| `1e400`, `NaN`, `Infinity` | refused |
| `0.30000000000000000000000001` | `0.3` (the nearest double) |
| `{"a":1,"a":2}` | `{"a":2}` (the last wins) |
| `"\u00e9"`, `"\/"` | `"é"`, `"/"` |
| trailing commas, comments, single quotes, two values | refused |

### From Python

| Python | JSON |
|--------|------|
| `None`, `True`, `False` | `null`, `true`, `false` |
| `int` (and subclasses, e.g. `IntEnum`) | integer, if it fits `i64` or `u64` |
| `float` | number, if finite |
| `str` | string, if it has no lone surrogate |
| `list`, `tuple` | list |
| `dict` (and subclasses) with `str` keys | map |
| anything else (`bytes`, `set`, other objects) | refused (`TypeError`) |

Out-of-range numbers, NaN, surrogates and nesting past 127 raise
`ValueError`; wrong types and non-`str` keys raise `TypeError`.

## `fb1`: bytes

The body is the bytes as given.

## Kinds in use

| kind | recipe | body | used by |
|------|--------|------|---------|
| `value` | `fj1` | any value (`json_hash`); a dependent's digest is the value `{"content": content, "depends": its pinned versions, sorted}`, a cycle's component hash the value of its members' digests, sorted | dependents, star_seed states and recipes |
| `configuration` | `fb1` | the canonical JSON of a configuration as `{domain: value}`, a conflict as its list of candidates (`configuration_id`) | domains |
| `blob` | `fb1` | file content (`content_hash`, conflux blobs) | conflux, pedigree |
| `change` | `fb1` | see below | every log |
| `instance` | `fb1` | a conflux instance: files to blob ids, as canonical JSON | conflux |
| `commit` | `fb1` | a conflux commit, as canonical JSON | conflux |
| `state` | `fb1` | a conflux journal state, as canonical JSON | conflux |
| `log-state` | `fj1` | the state a log starts from (its initial state or keyframe), as the JSON its codec makes | logs at rest (`at_rest.py`) |
| `head` | `fj1` | a log at rest: `{"base", "changes", "clock", "previous", "retired", "state"}` (see `fancy_core/src/rest.rs`) | logs at rest |
| `undo-target` | `fb1` | the text of an undo target that isn't a digest | the log (cancels nothing) |

New kinds need no change to a recipe; listing them here keeps them known.

### `change`

```
body = canonical JSON of [clock, replica, covers]  ‖  "\n"  ‖  payload
```

- `clock` is a `u64`; `replica` any string; `covers` the written digests
  of the changes it replaces, sorted, `[]` for an ordinary change.
- Canonical JSON holds no raw newline, so the first newline ends the
  header.

## Where digests are kept

- conflux objects: `objects/<recipe>/<2 hex>/<62 hex>`.
- pedigree events: `.pp/events/<recipe>/<2 hex>/<64 hex>.jsonl`.
- Shown to people (and typed back as prefixes): hex digits only, via
  `short_of`. A prefix may carry its recipe (`fb1:9f2c`).

## No older recipes

The SHA-256 hashes fancy_types made before the core are not read, verified
or migrated. Stores made with them (conflux repositories, `.pp`, star_seed
`runs/`) are made again from their sources.
