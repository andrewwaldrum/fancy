# Source this from anywhere (`source pedigree/init.sh`): pedigree's scripts on
# the PATH. The scripts run the python in use.
_pedigree_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-${(%):-%x}}")" && pwd)"
export PATH="$_pedigree_dir/scripts:$PATH"
unset _pedigree_dir
