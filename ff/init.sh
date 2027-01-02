# Source this from anywhere (`source ff/init.sh`): ff's scripts on the PATH,
# and ff's shell completion. The scripts run the python in use; completion
# asks `ff` only when you press tab, so no python is needed here.
_ff_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-${(%):-%x}}")" && pwd)"
export PATH="$_ff_dir/scripts:$PATH"

if [[ -n "$ZSH_VERSION" ]]; then
    source "$_ff_dir/src/ff/shell/ff.zsh"
elif [[ -n "$BASH_VERSION" ]]; then
    source "$_ff_dir/src/ff/shell/ff.bash"
fi
unset _ff_dir

# FFOUTMODE=git
# FFOUTMODE=json
# FFOUTMODE=script