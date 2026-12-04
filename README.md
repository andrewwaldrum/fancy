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

Requires Python 3.10+.

```sh
python3.12 -m pip install -e .         # installs `ff` and `fancy-gen-data`
# or without installing:
PYTHONPATH=src python3.12 -m fancy.ff status
PYTHONPATH=src python3.12 examples/store_demo.py
```

## Test

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests
# or: pytest
```

## Benchmark

```sh
python3.12 benchmarks/bench_ff.py                   # scale small (~90s)
python3.12 benchmarks/bench_ff.py -s medium -r 3    # tiny|small|medium|large, best of 3
python3.12 benchmarks/bench_ff.py -g text -g bigfile
python3.12 benchmarks/bench_ff.py -o before.json    # save, then later:
python3.12 benchmarks/bench_ff.py -c before.json    # compare (±% per step)
```
