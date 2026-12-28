# Decides whether a kill, pkill or killall may go ahead. Sourced in a subshell
# by env.bash and wrap.bash, so it may change any setting it likes.
#
# _bot_kill_guard COMMAND ARGS...
#   COMMAND is `kill` for the one built into bash, else the path of the real one.
#   77: refused, and the reason is printed. Anything else: go ahead.

_refuse() {  # PID, or "all"
    local what
    case ${_why[$1]-} in
        manager) what="$1 is systemd --user, which runs the whole desktop and every session on this machine" ;;
        bot) what="$1 is the bot that runs this session" ;;
        session) what="$1 is the Claude CLI that runs this session" ;;
        parent) what="$1 is a parent of the bot that runs this session" ;;
        *) what="-1 is every process of this user, the desktop included" ;;
    esac
    printf '%s: refused, nothing was sent: %s.\n%s\n' "${_cmd##*/}" "$what" \
        'Never kill a parent pid: when the process that started yours is gone, its parent is systemd --user. Kill only the exact pid you started (take $! right after you start it), or start the job with setsid and stop that group.' >&2
    exit 77
}

_stat() {  # PID: sets _ppid and _pgrp
    local line
    _ppid= _pgrp=
    { read -r line < "/proc/$1/stat"; } 2>/dev/null || return 1
    # The name comes second, in brackets, and may hold spaces and brackets.
    set -- ${line##*) }
    _ppid=$2 _pgrp=$3
}

_load() {
    local entry pid bot= parent
    declare -gA _why=()
    for entry in ${BOT_KILL_GUARD_PIDS-}; do
        pid=${entry#*=}
        [[ $pid =~ ^[0-9]+$ ]] || continue
        _why[$pid]=${entry%%=*}
        [[ $entry != bot=* ]] || bot=$pid
    done
    # The CLI names itself, and it is also what the bot started above this shell.
    pid=${CLAUDE_PID-}
    [[ ! $pid =~ ^[0-9]+$ || -n ${_why[$pid]-} ]] || _why[$pid]=session
    pid=$$
    while [[ -n $bot ]] && _stat "$pid" && (( _ppid > 1 )); do
        parent=$_ppid
        if [[ $parent == "$bot" ]]; then
            : "${_why[$pid]:=session}"
            break
        fi
        pid=$parent
    done
}

_check_pid() {
    [[ -z ${_why[$1]-} ]] || _refuse "$1"
}

_check_group() {
    local pid
    for pid in "${!_why[@]}"; do
        if _stat "$pid" && [[ $_pgrp == "$1" ]]; then _refuse "$pid"; fi
    done
}

_check_name() {
    local pid comm
    for pid in "${!_why[@]}"; do
        { read -r comm < "/proc/$pid/comm"; } 2>/dev/null || continue
        [[ $comm != "$1" ]] || _refuse "$pid"
    done
}

_harmless() {  # signal 0 only asks
    [[ $1 == 0 || ${1^^} == EXIT ]]
}

_check_kill() {
    local signal= target
    while (( $# )); do
        case $1 in
            --) shift; break ;;
            # These print something and send nothing.
            -l*|-L|--list*|--table|-h|--help|-V|--version|-p|--pid|-d|--show-process-state) return 0 ;;
            -s|-n|--signal) signal=${2-}; shift ;;
            --signal=*) signal=${1#*=} ;;
            -q|--queue) shift ;;
            --timeout) shift 2 ;;
            -a|--all|-r|--require-handler|--verbose|--queue=*) ;;
            # Only the first one is a signal. After it, -123 is a process group.
            -[sn]?*) [[ -z $signal ]] || break; signal=${1:2} ;;
            -*) [[ -z $signal ]] || break; signal=${1#-} ;;
            *) break ;;
        esac
        shift
    done
    ! _harmless "$signal" || return 0
    for target; do
        if [[ $target =~ ^[0-9]+$ ]]; then
            target=$(( 10#$target ))
            if (( target )); then
                _check_pid "$target"
            elif _stat "$$"; then
                _check_group "$_pgrp"  # 0: the group this shell is in
            fi
        elif [[ $target =~ ^-[0-9]+$ ]]; then
            target=$(( 10#${target#-} ))
            (( target != 1 )) || _refuse all
            _check_group "$target"
        elif [[ $_cmd == */* && $target != %* ]]; then
            _check_name "$target"  # only the program takes a name
        fi
    done
}

# What pgrep needs to find the same processes: the pattern and the filters,
# without the signal and without what only pkill knows.
_check_pkill() {
    local -a probe=()
    local arg rest kept char found
    while (( $# )); do
        arg=$1
        shift
        case $arg in
            --) probe+=(-- "$@"); break ;;
            --signal) ! _harmless "${1-}" || return 0; shift ;;
            --signal=*) ! _harmless "${arg#*=}" || return 0 ;;
            --queue) shift ;;
            --queue=*|--echo|--mrelease|--count|--require-handler) ;;
            --*|-) probe+=("$arg") ;;
            -*)
                rest=${arg#-}
                if [[ $rest =~ ^[0-9]+$ || ${#rest} -gt 1 ]] && builtin kill -l "$rest" &>/dev/null; then
                    ! _harmless "$rest" || return 0
                    continue
                fi
                kept=
                while [[ -n $rest ]]; do
                    char=${rest:0:1}
                    rest=${rest:1}
                    case $char in
                        e|m|c|H) ;;
                        q) [[ -n $rest ]] || shift; rest= ;;
                        # These take a value: the rest, or the next word.
                        [gGOpPstuUFr])
                            kept+=$char$rest
                            if [[ -z $rest ]] && (( $# )); then
                                probe+=("-$kept" "$1")
                                kept=
                                shift
                            fi
                            rest= ;;
                        *) kept+=$char ;;
                    esac
                done
                [[ -z $kept ]] || probe+=("-$kept") ;;
            *) probe+=("$arg") ;;
        esac
    done
    for found in $(command pgrep "${probe[@]}" 2>/dev/null); do
        _check_pid "$found"
    done
}

# killall has no counterpart that only looks, but it can send signal 0 and say
# to whom.
_check_killall() {
    local -a probe=()
    local arg line
    while (( $# )); do
        arg=$1
        shift
        case $arg in
            --) probe+=(-- "$@"); break ;;
            -l|--list|-V|--version) return 0 ;;
            -s|--signal) ! _harmless "${1-}" || return 0; shift ;;
            --signal=*) ! _harmless "${arg#*=}" || return 0 ;;
            --wait|--interactive|--quiet|--verbose) ;;
            -[uyonZ]|--user|--younger-than|--older-than|--ns|--context) probe+=("$arg" "${1-}"); shift ;;
            --*) probe+=("$arg") ;;
            -*)
                if [[ ${#arg} -gt 2 || $arg == -[0-9] ]] && builtin kill -l "${arg#-}" &>/dev/null; then
                    ! _harmless "${arg#-}" || return 0
                    continue
                fi
                # Waiting and asking are for the real one.
                arg=${arg//[wiqv]/}
                [[ $arg == - ]] || probe+=("$arg") ;;
            *) probe+=("$arg") ;;
        esac
    done
    while read -r line; do
        if [[ $line =~ \(pgid\ ([0-9]+)\) ]]; then
            _check_group "${BASH_REMATCH[1]}"
        elif [[ $line =~ \(([0-9]+)\) ]]; then
            _check_pid "${BASH_REMATCH[1]}"
        fi
    done < <(timeout 5 "$_cmd" -0 -v "${probe[@]}" 2>&1 </dev/null)
}

_bot_kill_guard() {
    set +efux
    IFS=$' \t\n'
    LC_ALL=C
    shopt -u nocasematch
    trap - ERR DEBUG RETURN EXIT
    _cmd=$1
    shift
    _load
    case ${_cmd##*/} in
        kill) _check_kill "$@" ;;
        pkill) _check_pkill "$@" ;;
        killall) _check_killall "$@" ;;
    esac
    return 0
}
