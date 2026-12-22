
export PYTHONPATH=$(pwd)/src:$PYTHONPATH
export PATH=$(pwd)/scripts:$PATH

alias python="python3.12"

alias example="python examples/cftd_example.py"

# Functions rather than aliases, so the shell can complete them.
function cit() 
{ 
    python3.12 -m conflux.vcs "$@"; 
}
function ii() 
{ 
    python3.12 -m conflux.vcs.ii "$@"; 
}
function pedigree()
{
    python3.12 -m conflux.pedigree "$@";
}
if [ -n "$ZSH_VERSION" ]; 
then
    eval "$(cit completion zsh)"
elif [ -n "$BASH_VERSION" ]; 
then
    eval "$(cit completion bash)"
fi
