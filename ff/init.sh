# Source this from anywhere (`source ff/init.sh`): the checkout's venv, which
# gives `python`, `ff`, `ii` and `pedigree`; ff's scripts on the PATH; and
# ff's shell completion.
_ff_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-${(%):-%x}}")" && pwd)"
# Activating again would deactivate first, dropping what was added to PATH since.
if [[ "$VIRTUAL_ENV" != "$(cd "$_ff_dir/.." && pwd)/.venv" ]]; then
    source "$_ff_dir/../.venv/bin/activate"
fi
export PATH="$_ff_dir/scripts:$PATH"

alias example="python $_ff_dir/../fancy_types/examples/value_example.py"

if [[ -n "$ZSH_VERSION" ]]; then
    eval "$(ff completion zsh)"
elif [[ -n "$BASH_VERSION" ]]; then
    eval "$(ff completion bash)"
fi
unset _ff_dir
