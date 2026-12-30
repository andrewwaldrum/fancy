#!/bin/bash
# Source this file (`source init.sh`): az's tools, and the checkout's venv,
# which gives `python`, `pytest`, `ff`, `cit`, `pedigree` and `star_seed`
# (make it with scripts/setup_python).

FANCY_ROOT="/Users/andrew/Dev/fancy"
source "$FANCY_ROOT/az/init.sh"
source "$FANCY_ROOT/.venv/bin/activate"

alias star_seed="echo [$FANCY_ROOT/.venv/bin/star_seed] && $FANCY_ROOT/.venv/bin/star_seed"