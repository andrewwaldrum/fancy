# Completion for cit and ii in zsh. Load it with:  eval "$(cit completion zsh)"
# Each completes by asking itself: `cit __complete -- WORDS`.
(( $+functions[compdef] )) || { autoload -Uz compinit && compinit; }
_cit_complete() {
    local -a found open other
    found=("${(@f)$(${words[1]} __complete -- "${(@)words[2,CURRENT]}" 2>/dev/null)}")
    found=(${found:#})
    open=(${(M)found:#*[/:=]})
    other=(${found:#*[/:=]})
    (( ${#other} )) && compadd -Q -- "${other[@]}"
    (( ${#open} )) && compadd -Q -S '' -- "${open[@]}"
    return 0
}
compdef _cit_complete cit ii
