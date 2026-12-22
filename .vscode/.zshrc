unset ZDOTDIR
[[ -r ~/.zshrc ]] && source ~/.zshrc
source "${${(%):-%x}:A:h:h}/init.sh"
