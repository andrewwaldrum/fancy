# conflux

Conflict-free data types: values that replicas edit apart and merge.
Standalone: it does not depend on fancy.

```
conflux/
  src/conflux/cfdt.py      Change, Log, Adapter (pure); Value (mutable handle)
  examples/                runnable examples
  tests/                   unittest suite
```

Run from this directory:

```sh
PYTHONPATH=src python3.12 examples/cftd_example.py
PYTHONPATH=src python3.12 -m unittest discover -s tests
pip install -e .           # or install it instead of setting PYTHONPATH
```
