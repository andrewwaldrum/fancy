
export PYTHONPATH=$(pwd)/src:$PYTHONPATH

alias python="python3.12"

alias example="python examples/cftd_example.py"

# A function rather than an alias, so the shell can complete it.
function cit() 
{ 
    python3.12 -m conflux.vcs "$@"; 
}
if [ -n "$ZSH_VERSION" ]; 
then
    eval "$(cit completion zsh)"
elif [ -n "$BASH_VERSION" ]; 
then
    eval "$(cit completion bash)"
fi
