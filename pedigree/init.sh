# Source this from pedigree (`source init.sh`): the checkout's venv, which
# gives `python`, `pedigree` and `cit`, and this project's scripts.
source "$(cd .. && pwd)/.venv/bin/activate"
export PATH=$(pwd)/scripts:$PATH
