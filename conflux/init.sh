# Source this from conflux (`source init.sh`): the checkout's venv, which
# gives `python`, `cit`, `ii` and `pedigree`, and this project's scripts.
source "$(cd .. && pwd)/.venv/bin/activate"
export PATH=$(pwd)/scripts:$PATH

alias example="python ../fancy_types/examples/value_example.py"

if [ -n "$ZSH_VERSION" ]; 
then
    eval "$(cit completion zsh)"
elif [ -n "$BASH_VERSION" ]; 
then
    eval "$(cit completion bash)"
fi
