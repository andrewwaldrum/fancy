"""fancy_data_store: the plumbing under ff, and under anything that keeps
its data in a versioned store.

A store keeps content-addressed objects, and the histories of changes that
build them. Files are one medium for it, not what it's for: ff's files
are one schema of data in it, and the store's own layout on disk is the
store's business (fancy_types.store: memory, packs or loose objects).

    objects         the content-addressed objects: blob, instance, change,
                    commit, state
    files           the files CRDT: how changes edit a tree of files
    history         the commit graph, and the changes behind each instance
    source_control  files in a repository (git, and others), read as data

ff is the porcelain on this: the work tree, the index, commands, and the
command line.
"""

__version__ = "0.1.0"
