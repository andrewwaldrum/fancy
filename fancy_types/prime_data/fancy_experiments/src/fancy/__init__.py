"""fancy: content-addressed structured data, and the ff version control
tool built on it.

    fancy.store     Store: immutable, hashed, diffable structure/content split
    fancy.objects   persisting Stores as loose objects or single-file archives
    fancy.formats   file bytes <-> values (text lines, bytes, parsed data)
    fancy.ff        the ff command line tool
    fancy.gen_data  deterministic test data generator

Requires Python 3.10+.
"""

__version__ = "0.1.0"
