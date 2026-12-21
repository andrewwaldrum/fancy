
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
    python3.12 -c 'import sys; from conflux.pedigree.cli import main; sys.exit(main())' "$@";
}
if [ -n "$ZSH_VERSION" ]; 
then
    eval "$(cit completion zsh)"
elif [ -n "$BASH_VERSION" ]; 
then
    eval "$(cit completion bash)"
fi
