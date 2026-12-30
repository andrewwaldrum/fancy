# Completion for cit and ii in bash. Load it with:  eval "$(cit completion bash)"
# Each completes by asking itself: `cit __complete -- WORDS`.
_cit_complete() {
    # bash splits words at ":" and "=" (COMP_WORDBREAKS): join them back,
    # so "path:src" and "status=open" reach cit whole.
    local words=() w n i cur="${COMP_WORDS[COMP_CWORD]}"
    for (( i = 1; i <= COMP_CWORD; i++ )); do
        w="${COMP_WORDS[i]}"
        n=${#words[@]}
        if (( n > 0 )) && [[ "$w" == [:=] || ( -n "$w" && "${words[n-1]}" == *[:=] ) ]]; then
            words[n-1]="${words[n-1]}$w"
        else
            words+=("$w")
        fi
    done
    local partial="${words[${#words[@]}-1]}"
    local keep="${partial%"$cur"}"  # the part bash won't replace
    local IFS=$'\n'
    COMPREPLY=($("${COMP_WORDS[0]}" __complete -- "${words[@]}" 2>/dev/null))
    if [[ -n "$keep" ]]; then
        COMPREPLY=("${COMPREPLY[@]#"$keep"}")
    fi
    if [[ ${#COMPREPLY[@]} -eq 1 && "${COMPREPLY[0]}" == *[/:=] ]]; then
        compopt -o nospace 2>/dev/null
    fi
}
complete -F _cit_complete cit ii
