# fancy
playground for data types and other experiments.

- `fancy.store`: immutable, hashed, diffable Stores (structure split from content)
- `fancy.objects`: Stores as git-like loose objects or single-file archives
- `fancy.formats`: file bytes <-> values (text lines, bytes, parsed JSON/CSV/...)
- `fancy.ff`: `ff`, a version control tool built on Store
- `fancy.gen_data`: deterministic test data from generated Python ASTs

## Layout

```
src/fancy/    the package
tests/        unittest tests (also run under pytest)
examples/     runnable demos
benchmarks/   timing benchmarks (tests/ only runs them at tiny scale)
```

## Use

One venv for the whole checkout (Python 3.15), every project installed in it editable:

```sh
scripts/setup_python                   # makes .venv
source .venv/bin/activate              # python, pytest, ff, fancy-gen-data
ff status
python examples/store_demo.py
```

## Test

```sh
pytest
# or: python -m unittest discover -s tests
```

## Benchmark

```sh
python benchmarks/bench_ff.py                   # scale small (~90s)
python benchmarks/bench_ff.py -s medium -r 3    # tiny|small|medium|large, best of 3
python benchmarks/bench_ff.py -g text -g bigfile
python benchmarks/bench_ff.py -o before.json    # save, then later:
python benchmarks/bench_ff.py -c before.json    # compare (±% per step)
```
