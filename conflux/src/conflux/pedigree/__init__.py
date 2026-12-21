"""Pedigree: a hash for every module, class, function, method, and value
in some Python code, which changes when it or anything it depends on
changes, however indirectly; and tags on those hashes ("Tested.Unit",
"Dev.Good") that hold while the code and all it depends on are unchanged.

    trees   the files to scan, as data: the work tree, or a revision read
            from git's or cit's objects without checking it out.
    scan    source -> definitions: each one's content hash (its own code,
            as parsed) and the dotted names it uses.
    link    those names -> definitions across modules, or external
            packages at their release versions.
    state   versions as Domains, pedigrees as Dependents; `observe` a scan
            to re-pin everything and see what moved, and why.
    store   all that in a folder (.pp): a snapshot, and events per hash.
    vcs     the one link to cit: `.pp` as a cit store, commits to it.
    cli     the `pedigree` command (see `pedigree --help`).
"""

from .link import Index, Needs, external, index, match, needs
from .scan import Definition, ModuleScan, Source, scan, scan_module, scan_tree
from .state import Moved, Pedigree, closure, empty, observe, pedigrees
from .store import Event, add_event, events, find, load, save, tags
