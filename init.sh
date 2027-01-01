#!/bin/bash
# Source this file (`source init.sh`): az's tools and prompt, and each
# project's scripts on the PATH. It never activates a venv: source it in a
# plain shell, or after `source .venv/bin/activate`, and your prompt stays
# yours. The scripts run the python in use.

FANCY_ROOT="/Users/andrew/Dev/fancy"
source "$FANCY_ROOT/az/init.sh"
source "$FANCY_ROOT/ff/init.sh"
source "$FANCY_ROOT/pedigree/init.sh"
export PATH="$FANCY_ROOT/fancy_types/scripts:$FANCY_ROOT/star_seed/scripts:$PATH"

alias example="python $FANCY_ROOT/fancy_types/examples/value_example.py"
