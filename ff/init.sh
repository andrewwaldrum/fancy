# Source this from anywhere (`source ff/init.sh`): ff's scripts on the PATH,
# and ff's shell completion. The scripts find the venv themselves.
_ff_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-${(%):-%x}}")" && pwd)"
export PATH="$_ff_dir/scripts:$PATH"

if [[ -n "$ZSH_VERSION" ]]; then
    eval "$(ff completion zsh)"
elif [[ -n "$BASH_VERSION" ]]; then
    eval "$(ff completion bash)"
fi
unset _ff_dir
