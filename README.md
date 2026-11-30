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
