# fancy_data_store

The plumbing under [ff](../ff/README.md), and under anything that keeps
its data in a versioned store: content-addressed objects, and the
histories of changes that build them. ff is the porcelain on it: the work
tree, the index, commands, and the command line.

Files are one medium here, not the point. A tool's data (an issue
tracker's items, a pedigree's records) is a schema of objects and
changes. How it's laid out on disk is the store's business: it's built on
[fancy_types](../fancy_types/README.md)' stores (memory, packs, loose
objects) and its logs at rest (`at_rest`: a `Versioned` saved and loaded
under a ref).

```
fancy_data_store/
  src/fancy_data_store/objects.py         blob, instance, change, commit, state objects
  src/fancy_data_store/files.py           the files CRDT: changes that edit a tree of files
  src/fancy_data_store/history.py         the commit graph, and the changes behind an instance
  src/fancy_data_store/source_control/    files in a repository, read as data (git here;
                                          ff's own kind is ff's CitUtil)
  tests/                                  unittest suite
```

Run from this directory, in the checkout's venv: `pytest -q`.

It was carved out of ff, and its modules still take an objects folder (a
`Path`) rather than a store. See [PLAN.md](../PLAN.md) for where it's going.
