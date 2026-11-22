# Sourced by /etc/bash.bashrc for interactive shells only.
[[ $- == *i* ]] || return 0
[[ ${__rx_ssh_hook_loaded-} == 1 ]] && return 0
__rx_ssh_hook_loaded=1
__rx_ssh_armed=0
__rx_ssh_old_debug=''

__rx_ssh_report() {
    /usr/bin/python3 -I /usr/local/lib/roamerx/ssh_activity.py "$@" >/dev/null 2>&1
}

__rx_ssh_prompt_begin() {
    local rx_status=$?
    __rx_ssh_armed=0
    __rx_ssh_report register
    return "$rx_status"
}

__rx_ssh_prompt_end() {
    local rx_status=$?
    __rx_ssh_armed=1
    return "$rx_status"
}

__rx_ssh_debug() {
    local rx_status=$1 rx_command=$2 rx_prompt
    if [[ $__rx_ssh_armed == 1 && $rx_command != __rx_ssh_* && ${#BASH_SOURCE[@]} == 1 && ${#FUNCNAME[@]} == 1 ]]; then
        for rx_prompt in "${PROMPT_COMMAND[@]}"; do
            [[ $rx_command == "$rx_prompt" ]] && return 0
        done
        __rx_ssh_report command -- "$rx_command"
    fi
    if [[ -n $__rx_ssh_old_debug ]]; then
        return "$rx_status"
    fi
    return 0
}

__rx_ssh_install() {
    __rx_ssh_old_debug=$__rx_ssh_saved_debug
    if [[ -n $__rx_ssh_old_debug ]]; then
        __rx_ssh_old_debug=${__rx_ssh_old_debug#trap -- }
        __rx_ssh_old_debug=${__rx_ssh_old_debug% DEBUG}
        eval "__rx_ssh_old_debug=$__rx_ssh_old_debug"
    fi
    __rx_ssh_debug_trap='__rx_ssh_debug "$?" "$BASH_COMMAND"'
    [[ -z $__rx_ssh_old_debug ]] || __rx_ssh_debug_trap+=$'\n'"$__rx_ssh_old_debug"
    trap "$__rx_ssh_debug_trap" DEBUG
    PROMPT_COMMAND[0]=__rx_ssh_prompt_begin
    __rx_ssh_prompt_begin
    return "$1"
}

# Bash hides DEBUG inside sourced files and functions. Save it at the first
# top-level prompt, after the user's rc files have installed their handlers.
PROMPT_COMMAND=('__rx_ssh_prompt_status=$? __rx_ssh_trace_flags=$-; set +T; __rx_ssh_saved_debug=$(trap -p DEBUG); [[ $__rx_ssh_trace_flags != *T* ]] || set -T; __rx_ssh_install "$__rx_ssh_prompt_status"' "${PROMPT_COMMAND[@]}" __rx_ssh_prompt_end)
