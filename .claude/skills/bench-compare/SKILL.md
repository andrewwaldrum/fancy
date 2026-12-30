---
name: bench-compare
description: Measure performance before and after a change with the repo's own benchmarks, and report what got slower or faster. Use for performance work, or when a change touches a hot path in fancy_types or ff.
argument-hint: "[fancy_types | ff]"
---
Compare performance before and after a change to: $ARGUMENTS

Slower isn't a failure, but it should be known.

1. Take the "before" numbers from code without the change. If the change is already made, use a temporary `git worktree` at HEAD (or at the commit before it): build the core there first, and put the worktree's `fancy_types/src`, `fancy_data_store/src`, `ff/src`, `pedigree/src` and `ii/src` on PYTHONPATH, since the venv's editable installs point at this checkout.
2. Make or keep the change. If Rust changed, build it again.
3. Take the "after" numbers with the same command, on the same machine, with nothing else heavy running.
4. Run whichever fits. Write results to a temporary folder unless asked to keep them; don't overwrite the baselines in `bench/` or `benchmarks/reports/`.

**fancy_types**, from `fancy_types`:
```sh
python bench/bench_fancy.py "$OUT/before.json"      # then after.json
cargo run --release -p fancy_core --bin bench_recipes   # the Rust alone
```

**ff**, from `ff`. `quick` is the preset to start with; `full` makes a 500 MB file and needs a lot of memory, so ask first:
```sh
python benchmarks/run.py --preset quick --label before --out "$OUT"
python benchmarks/compare.py "$OUT"/<before>.json "$OUT"/<after>.json
```

5. Report a table: operation, size, before, after, ratio. Run anything that moved by more than about 10% a second time before calling it real. If time grows faster than the size does, say so: that matters more than a constant factor.
