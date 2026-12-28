# Read by every bash of a session (BASH_ENV). See __init__.py.
# Small on purpose: it runs before every script a session starts.

# The BASH_ENV that was there before this one. bash expands the value of
# BASH_ENV, so this does too.
if [ -n "${BOT_KILL_GUARD_NEXT-}" ]; then
    eval "_bot_guard_next=\"$BOT_KILL_GUARD_NEXT\""
    [ ! -r "$_bot_guard_next" ] || . "$_bot_guard_next"
    unset -v _bot_guard_next
fi

kill() {
    local _bot_guard_rc=0
    # `-0` only asks whether a process is there.
    if [ "${1-}" != "-0" ] && [ -r "${BOT_KILL_GUARD-}/guard.bash" ]; then
        # In a subshell, so nothing of the guard ends up in this one.
        ( . "$BOT_KILL_GUARD/guard.bash" && _bot_kill_guard kill "$@" ) || _bot_guard_rc=$?
        # 77 is "refused". Anything else is the guard's own trouble.
        [ "$_bot_guard_rc" -ne 77 ] || return 1
    fi
    builtin kill "$@"
}
