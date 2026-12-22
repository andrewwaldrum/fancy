#!/bin/bash
# Source this file (`source init.sh`) so the alias reaches your shell.
# Or install the package instead: python3.12 -m pip install -e . (gives `ff`).

FANCY_ROOT="/Users/andrew/Dev/fancy"
source "$FANCY_ROOT/az/init.sh"
alias ff="PYTHONPATH=$FANCY_ROOT/src python3.12 -m fancy.ff"
