# What bin/kill, bin/pkill and bin/killall do: ask, then become the real one.
_name=${0##*/}
_here=${BASH_SOURCE[0]%/*}
_real=
IFS=: read -ra _dirs <<< "$PATH"
for _dir in "${_dirs[@]}"; do
    # Any guard, also the one of another checkout: two would call each other.
    case ${_dir%/} in */kill_guard/bin) continue ;; esac
    if [[ -f ${_dir:-.}/$_name && -x ${_dir:-.}/$_name ]]; then
        _real=${_dir:-.}/$_name
        break
    fi
done
if [[ -z $_real ]]; then
    echo "$_name: command not found" >&2
    exit 127
fi
( . "$_here/guard.bash" && _bot_kill_guard "$_real" "$@" )
[[ $? -ne 77 ]] || exit 1
exec -a "$_name" "$_real" "$@"
