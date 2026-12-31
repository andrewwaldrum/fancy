# Source this from anywhere (`source pedigree/init.sh`): the checkout's venv,
# which gives `python`, `pedigree` and `ff`, and pedigree's scripts on the PATH.
_pedigree_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-${(%):-%x}}")" && pwd)"
# Activating again would deactivate first, dropping what was added to PATH since.
if [[ "$VIRTUAL_ENV" != "$(cd "$_pedigree_dir/.." && pwd)/.venv" ]]; then
    source "$_pedigree_dir/../.venv/bin/activate"
fi
export PATH="$_pedigree_dir/scripts:$PATH"
unset _pedigree_dir
