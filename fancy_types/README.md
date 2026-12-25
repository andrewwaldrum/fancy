# fancy_types

Conflict-free data types: values that replicas edit apart and merge. A
versioned value is an initial state plus a log of changes, each stamped
with a Lamport clock and its replica's name and named by its hash.
Replicas holding the same changes hold the same value, whatever order the
changes arrived in. Standalone: no dependencies outside the standard
library. conflux (cit, pedigree) and star_seed are built on it.

```
fancy_types/
  src/fancy_types/hashing.py      canonical JSON, content hashes
  src/fancy_types/change.py       Change: one edit, by hash; ordering, replay, undo
  src/fancy_types/versioned.py    Versioned: a replica's log of changes over a state
  src/fancy_types/squash.py       squash methods, Keyframe: making history smaller
  src/fancy_types/horizon.py      when history is final, and when all agree to forget it
  src/fancy_types/value.py        Value: edits like an int, dict, list, or set
  src/fancy_types/dependent.py    Dependent: a Value pinning what a thing depends on
  src/fancy_types/domains.py      Domain, Domains: named parts and their versions
  src/fancy_types/lists.py        as_list: one value or many, as a list
  examples/                       runnable examples
  tests/                          unittest suite (pytest runs it too)
```

Run from this directory:

```sh
PYTHONPATH=src python3.12 examples/value_example.py
PYTHONPATH=src python3.12 -m unittest discover -s tests
pytest                     # pyproject puts src on the path
pip install -e .           # or install it instead of setting PYTHONPATH
```

```python
>>> from fancy_types import Value
>>> alice, bob = Value(1, replica="alice"), Value(1, replica="bob")
>>> alice += 1
>>> bob += 1
>>> alice.sync(bob)
>>> alice.value, bob.value
(3, 3)
```

## Making history smaller

A `Versioned` grows with every change. Two operations shrink it:

```python
log.squash(through=clock)                              # drop_redundant (default)
log.squash(through=clock, method=combine_with(diff))   # one change for the run
log.rebase(log.keyframe(through=clock))                # forget it: start from the state
```

- `drop_redundant` keeps only the changes the state needs. It makes no new
  change, so each replica drops its own, and it never takes them back.
- `combine_with(diff)` writes one change that does the run's work and
  *covers* it (`Change.covers`). Wherever that change arrives, the
  originals are dropped, so the squash spreads by ordinary sync.
  `value.replace_whole` is the diff for a `Value`.
- `keyframe` is the state at a clock. `rebase` starts from one and forgets
  every change at or before it, ignoring any that arrive later.

All three are safe only below a horizon, a clock no change can still
arrive at or before. Below it every replica holds the same changes, so
each makes the same squash and the same keyframe *on its own*. Replicas
need to agree only on when, never on what. `horizon.py` covers the when:

1. **Final.** A clock only grows, so once a replica has taken everything
   another held, nothing that one writes later can sort earlier. The lowest
   such clock across every replica is final (`horizon_of`).
2. **Marked.** Each replica keyframes at the same snapped clocks below its
   horizon (`snap_to`), and advertises *marks* (clock → state digest) with
   the sync it already does.
3. **Agreed.** The latest clock every replica has marked with the same
   digest (`agreed_clock`) is held in full by all of them. Each one rebases
   there whenever it learns of the agreement. A digest that differs is
   divergence, and that clock is never agreed (`diverged_clocks`).

No extra round of messages and no coordinator. A replica that is down holds
every horizon back, so nothing is forgotten without it. A new replica can
start from a peer's keyframe and pull the rest.
