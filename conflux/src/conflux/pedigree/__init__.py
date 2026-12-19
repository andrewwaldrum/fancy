"""Pedigree: a hash for every module, class, function, method, and value
in some Python code, which changes when it or anything it depends on
changes, however indirectly.

    scan    source -> definitions: each one's content hash (its own code,
            as parsed) and the dotted names it uses.
    link    those names -> definitions across modules, or external
            packages at their release versions.
    state   versions as Domains, pedigrees as Dependents; `observe` a scan
            to re-pin everything and see what moved, and why.

Usage:
    pedigree src                      every definition and its pedigree
    pedigree src --state ped.json     record into ped.json; show what moved
    pedigree src --show NAME          one definition: what it depends on

This stands apart from the vcs; nothing here imports it.
"""

from .link import Index, Needs, external, index, match, needs
from .scan import Definition, ModuleScan, Source, scan, scan_module, sources
from .state import Moved, Pedigree, empty, load, observe, pedigrees, save
