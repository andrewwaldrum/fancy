"""conflux: tools built on fancy_types' conflict-free data types.

    vcs             cit: a git-style version control system whose merges
                    never conflict (objects, the files CRDT, history, repo,
                    commands, cli)
    pedigree        a hash for each function and class in some Python code,
                    that changes when anything it depends on changes
    source_control  git and cit behind one interface (SourceControl)

The data types themselves (Change, Versioned, Value, Dependent, Domains,
squash and horizon) are the fancy_types project, beside this one.
"""

__version__ = "0.1.0"
