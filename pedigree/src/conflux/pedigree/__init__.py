"""Pedigree: a hash for every module, class, function, method, and value
in some Python code, which changes when it or anything it depends on
changes, however indirectly; and tags on those hashes ("Tested.Unit",
"Dev.Good") that hold while the code and all it depends on are unchanged.

    python_files      the files to scan, as data: from disk, or a revision
                      read from git's or cit's objects, never checked out.
    scan              source -> definitions: each one's content hash (its
                      own code, as parsed) and the dotted names it uses.
    link              those names -> definitions across modules, or
                      external packages at their release versions.
    state             versions as Domains, pedigrees as Dependents;
                      `observe` a scan to re-pin it all and see what moved.
    store             all that in a folder (.pp): a snapshot, and events
                      per hash.
    store_versioning  the one link to cit: `.pp` as a cit store.
    workbook          tags as CSV, to edit and read back.
    cli               the `pedigree` command (see `pedigree --help`).
"""

from .link import Index, Needs, external, index, match, needs
from .scan import Definition, ModuleScan, Source, scan, scan_module, scan_python_files
from .state import Moved, Pedigree, closure, empty, observe, pedigrees
from .store import (
    Event,
    add_event,
    current_tags,
    find_store,
    load,
    read_events,
    save,
)
