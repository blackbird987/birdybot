"""PreToolUse hook: block ops against the main repo from a worktree, and
commands that can kill the user's systemd manager.

Runs as a standalone subprocess invoked by Claude Code's hook system.
Reads the proposed tool invocation from stdin (JSON envelope), inspects
it against a narrow denylist scoped to genuinely dangerous reachable
failure modes, and either allows (exit 0) or blocks (exit 2 with reason
on stderr — Claude Code's documented contract for blocking a tool call
and feeding the reason back to the model).

Hook protocol (verified against Claude Code 2.1.123):
  stdin: JSON like {"tool_name": "Edit", "tool_input": {"file_path": "..."}}
  exit 0 + empty stdout/stderr -> allow
  exit 2 + reason on stderr     -> block, reason fed to the model
  any other exit                -> Claude Code logs and treats as allow
                                   (so this hook fails open on bugs)

Configured per-worktree by the bot writing
``.claude/settings.local.json`` referencing this script by absolute
path. Paths are passed as positional argv (worktree path then repo
path) to avoid Claude Code's hook-env scrubbing; env vars are also
honored as a fallback for local manual runs.

A session in a main repo has no worktree to guard. The Claude provider's
build_command gives it this script with ``--kills-only`` as the only
argument: just the check on killing the manager, everything else passes.

Covered tools:
  Bash         : git -C <repo> unless it only reads (READ_SUBCOMMANDS),
                 --git-dir/--work-tree, rm -r <repo>,
                 git worktree remove <self>
  Bash         : (also with --kills-only) a parent pid that is looked up
                 and killed in one command, kill $PPID, kill -1, kill of a
                 pid that is a systemd now, pkill/killall that would hit
                 systemd or all of this user, systemctl --user exit,
                 loginctl terminate-user/kill-user
  Edit, Write,
  MultiEdit    — file_path under main repo (but NOT under worktree)
  NotebookEdit — notebook_path under main repo

Why both worktree and repo paths: the worktree lives *inside* the main
repo (under .worktrees/), so a path-prefix check against repo_path alone
would also block edits inside the worktree itself. Allow when the path
is equal-to-or-under the worktree; block when it's equal-to-or-under
the repo but not the worktree.

Not covered by the check on killing the manager: a kill inside a script
file, in a heredoc fed to a shell, or in Python and other code; a parent pid
kept in a file, an array or a function's argument; killing the children of a
looked-up parent (``pkill -P``); commands given to the Monitor tool; and any
session this hook is not installed in, such as a run on the API key fallback.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import sys


def _norm(p):
    return p.replace("\\", "/").rstrip("/")


def _is_windows():
    return os.name == "nt"


def _path_eq_or_under(candidate, parent):
    if not parent or not candidate:
        return False
    c = _norm(candidate)
    p = _norm(parent)
    if _is_windows():
        c = c.lower()
        p = p.lower()
    return c == p or c.startswith(p + "/")


def _block(reason):
    sys.stderr.write(reason)
    sys.stderr.flush()
    sys.exit(2)


def _allow():
    sys.exit(0)


# What `git -C <main repo>` may do. An explicit list, so a subcommand nobody
# thought about stays refused. `branch` and `worktree` also write, so they have
# their own rules in _is_read_only_git.
READ_SUBCOMMANDS = frozenset({
    "log", "show", "status", "diff", "rev-parse", "rev-list", "merge-base",
    "ls-files", "ls-tree", "cat-file", "describe", "blame", "grep",
    "for-each-ref",
})
# Harmless options that may stand between the path and the subcommand. `-c`
# is not one: it can set an alias or a program for git to run.
_GLOBAL_OPTIONS = frozenset({"--no-pager", "-P", "--no-optional-locks"})
_BRANCH_READ_OPTIONS = frozenset({"--list", "-l", "--show-current", "--contains", "-v", "-vv"})


def _simple_command(text):
    """The words of ``text`` up to where the shell would end the command.

    Returns ``(words, raw)``, or None when a quote never closes. That happens
    when the git call sits inside a quoted string (``bash -c "git -C ..."``),
    and what cannot be read is not waved through.
    """
    words, word, started, quote = [], "", False, ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"' and i + 1 < len(text):
                i += 1
                word += text[i]
            else:
                word += ch
        elif ch in "\"'":
            quote, started = ch, True
        elif ch == "\\" and i + 1 < len(text):
            i += 1
            if text[i] != "\n":
                word, started = word + text[i], True
        elif ch == "&" and (text[i - 1:i] == ">" or text[i + 1:i + 2] == ">"):
            word, started = word + ch, True  # 2>&1 and &>file, not a separator
        elif ch in ";|&\n)`":
            break
        elif ch.isspace():
            if started:
                words.append(word)
            word, started = "", False
        else:
            word, started = word + ch, True
        i += 1
    if quote:
        return None
    if started:
        words.append(word)
    return words, text[:i]


def _is_read_only_git(rest, hits_repo):
    """Whether ``git -C <main repo>`` followed by ``rest`` can only read."""
    parsed = _simple_command(rest)
    if parsed is None:
        return False
    words, raw = parsed
    while words and words[0] in _GLOBAL_OPTIONS:
        words.pop(0)
    if not words:
        return False
    sub, args = words[0], words[1:]
    # git takes a shortened long option, so --outp=x is --output=x.
    if any(a.startswith("--ou") for a in args):
        return False
    for m in re.finditer(r">[>|]?\s*([^\s>&]+)", raw):
        if hits_repo(m.group(1)):
            return False
    if sub == "worktree":
        return args[:1] == ["list"]
    if sub == "branch":
        options = {a.split("=", 1)[0] for a in args if a.startswith("-")}
        if not options <= _BRANCH_READ_OPTIONS:
            return False
        # A bare name creates a branch, also next to -v. Only the two options
        # that force listing turn it into a pattern.
        names = [a for a in args if not a.startswith("-") and not re.match(r"\d*[<>]", a)]
        return not names or bool(options & {"--list", "-l", "--contains"})
    # Also joined to other short options (-nOvim), or spelled short (--open).
    if sub == "grep" and any(re.match(r"--op|-[a-zA-Z0-9]*O", a) for a in args):
        return False  # opens the hits in a program of the caller's choice
    return sub in READ_SUBCOMMANDS


def _is_against_main_repo_bash(command, repo_path, worktree_path):
    if not repo_path:
        return False
    cmd_norm = command.replace("\\", "/")

    def _hits_repo_not_wt(target):
        # Strip surrounding quotes that the regex captured along with the path.
        target = target.strip().strip('"').strip("'")
        if not target:
            return False
        # Worktree lives *inside* the main repo, so check worktree first —
        # an edit equal-to-or-under the worktree is allowed even though it
        # would also match the main-repo prefix check.
        if worktree_path and _path_eq_or_under(target, worktree_path):
            return False
        return _path_eq_or_under(target, repo_path)

    for m in re.finditer(r"\bgit\s+-C\s+(\S+)", cmd_norm):
        # Same length as the command, so the offset holds in the original.
        if _hits_repo_not_wt(m.group(1)) and not _is_read_only_git(
            command[m.end():], _hits_repo_not_wt,
        ):
            return True
    for m in re.finditer(r"--(?:git-dir|work-tree)=(\S+)", cmd_norm):
        if _hits_repo_not_wt(m.group(1)):
            return True
    for m in re.finditer(r"\brm\s+((?:-\S+\s+)+)(\S+)", cmd_norm):
        flags_str, target = m.group(1), m.group(2)
        if "r" not in flags_str.lower():
            continue
        if _hits_repo_not_wt(target):
            return True
    return False


def _is_self_worktree_remove(command, worktree_path):
    if not worktree_path:
        return False
    cmd_norm = command.replace("\\", "/")
    for m in re.finditer(r"\bgit\s+worktree\s+remove\s+(?:-\S+\s+)*(\S+)", cmd_norm):
        target = m.group(1).strip().strip('"').strip("'")
        if _path_eq_or_under(target, worktree_path):
            return True
    return False


# --- Killing the user's service manager --------------------------------------
#
# On 2026-12-28 a session killed the parent of some leftover test processes.
# Their starter was gone, so the parent was `systemd --user`, and the desktop,
# every app, the bot and all sessions stopped. This catches the accident, not an
# attacker, so whatever it cannot read is let through: refusing ordinary cleanup
# would cost more than a miss.

MANAGER_REASON = (
    "Refusing a command that can kill the parent of a process, or the user's "
    "service manager itself. When whatever started a process is gone, its parent "
    "is `systemd --user`, the service that runs the desktop, every app, the bot "
    "and all Claude sessions, and one signal to it closes everything (this "
    "happened on 2026-12-28). Instead, kill a process by its own pid or with a "
    "specific `pkill -f` pattern. To be able to stop a whole group, start the job "
    "with `setsid` or `systemd-run --user --scope` and stop that group or scope."
)
_MANAGER_COMM = "systemd"
_MANAGER_CMDLINE = "/usr/lib/systemd/systemd --user"

# The word that ends a heredoc: quoted, or bare with or without a backslash.
_HEREDOC = re.compile(
    r"(?<!<)<<(?![<(])-?[ \t]*(?:([\"'])([^\"'\n]+)\1|\\?([A-Za-z_][\w.-]*))")
_ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)\+?=")
_SIGNAL_OPTION = re.compile(r"-(\d+|[A-Z]{2,}[0-9+-]*)")
_KEYWORDS = frozenset({"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"})
_SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
# Commands that run the command in their arguments, each with its options that
# take the next word as a value. Without those a value reads as the command.
_WRAPPERS = {
    "sudo": ("ugCDhprtTR", {"user", "group", "chdir", "host", "prompt", "role", "type"}),
    "command": ("", ()),
    "builtin": ("", ()),
    "exec": ("a", ()),
    "nohup": ("", ()),
    "env": ("uCS", {"unset", "chdir", "split-string"}),
    "timeout": ("ks", {"kill-after", "signal"}),
    "setsid": ("", ()),
    "nice": ("n", {"adjustment"}),
    "systemd-run": ("HMpuE", {"host", "machine", "property", "unit", "setenv", "slice", "uid",
                              "gid", "description", "working-directory", "nice"}),
    "xargs": ("adEILnPs", {"arg-file", "delimiter", "max-args", "max-chars", "max-procs"}),
}
_PROC_STAT = (False, False, False, True)  # the fields of /proc/<pid>/stat
# Commands whose output has the columns of their input. sed, cut and awk can
# change those, so they are looked at apart, and anything else is not followed.
_FILTERS = frozenset({
    "grep", "egrep", "fgrep", "rg", "head", "tail", "sort", "uniq", "tr", "cat", "tee", "paste",
})
# Per command that picks processes: short options with a value, and those of
# them that narrow the pick to something the manager is not part of.
_PICKERS = {
    "pkill": ("dgGPstuUFrO", "gGPstFrO"),
    "pgrep": ("dgGPstuUFrO", "gGPstFrO"),
    "killall": ("sunoyZ", "noyZ"),
    "pidof": ("o", ""),
}
_LONG_OPTIONS = {
    "signal": "signal", "user": "u", "euid": "u", "uid": "u",
    "full": "f", "exact": "x", "ignore-case": "i", "regexp": "r", "inverse": "v",
    **dict.fromkeys(("parent", "pgroup", "group", "session", "terminal", "pidfile", "older",
                     "older-than", "younger-than"), "narrow"),
}


class _Word:
    """One shell word: its text without quotes, and what the shell fills in."""

    def __init__(self):
        self.text = ""
        self.parts = []     # (variable, what follows it in ${...}) or the text of a $(...)
        self.input = False  # comes from <, <<< or <(...), so it is not an argument

    @property
    def commands(self):
        return [p for p in self.parts if isinstance(p, str)]


def _drop_heredocs(text):
    """``text`` without heredoc bodies: those are data, not commands."""
    pos = 0
    while True:
        m = _HEREDOC.search(text, pos)
        if not m:
            return text
        pos = m.end()
        start = text.find("\n", pos)
        if start < 0:
            continue
        end = re.compile(r"^[ \t]*" + re.escape(m.group(2) or m.group(3)) + r"[ \t]*$", re.M).search(text, start + 1)
        if end:
            text = text[:start] + text[end.end():]


def _closing(text, i, close):
    """Index of the ``close`` that ends what opened just before ``i``."""
    opener, depth, quote = {")": "(", "}": "{"}.get(close), 1, ""
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'":
            i += 1
        elif quote:
            if ch == quote:
                quote = ""
            elif quote == '"' and text.startswith("$(", i):
                i = _closing(text, i + 2, ")")
        elif ch in "\"'" and close != "`":
            quote = ch
        elif ch == close:
            depth -= 1
            if not depth:
                return i
        elif ch == opener:
            depth += 1
        i += 1
    return len(text)


def _expansion(text, i, word):
    """Read the ``$`` or backtick at ``i`` into ``word``; the index after it."""
    end = i
    if text[i] == "`":
        end = _closing(text, i + 1, "`")
        word.parts.append(text[i + 1:end])
    elif text.startswith("$(", i):
        end = _closing(text, i + 2, ")")
        if not text.startswith("$((", i):  # arithmetic runs nothing
            word.parts.append(text[i + 2:end])
    elif text.startswith("${", i):
        end = _closing(text, i + 2, "}")
        m = re.match(r"!?(\w+|[@*])(.*)", text[i + 2:end], re.S)
        if m:
            word.parts.append(m.groups())
    else:
        m = re.compile(r"\w+|[@*]").match(text, i + 1)
        if m:
            word.parts.append((m.group(), ""))
            end = m.end() - 1
    word.text += text[i:end + 1]
    return end + 1


def _pipelines(text):
    """``text`` as pipelines, each a list of commands, each a list of words.

    Only as much shell as this check needs. The target of an output redirection
    is left out, that of an input one stays as a word marked ``input``.
    """
    out, pipeline, words, word = [], [], [], None
    quote, redirect, i = "", "", 0

    def end_word():
        nonlocal word, redirect
        if word is not None:
            if redirect != ">":
                word.input = word.input or redirect == "<"
                words.append(word)
            word, redirect = None, ""

    def end_command(piped):
        nonlocal pipeline, words, redirect
        end_word()
        redirect = ""
        if words:
            pipeline.append(words)
        words = []
        if not piped and pipeline:
            out.append(pipeline)
            pipeline = []

    while i < len(text):
        ch, after = text[i], text[i + 1:i + 2]
        if quote == "'":
            if ch == "'":
                quote = ""
            else:
                word.text += ch
        elif ch == "\\":
            if after != "\n":
                word = word or _Word()
                # Between double quotes it only escapes these.
                word.text += after if not quote or after in '$`"\\' else ch + after
            i += 1
        elif ch == "`" or ch == "$" and after not in ("'", '"', ""):
            word = word or _Word()
            i = _expansion(text, i, word)
            continue
        elif quote:
            if ch == quote:
                quote = ""
            else:
                word.text += ch
        elif ch in "\"'":
            word, quote = word or _Word(), ch
        elif ch == "#" and word is None:
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
            continue
        elif ch in "<>" and after == "(":
            word = word or _Word()
            end = _closing(text, i + 2, ")")
            word.parts.append(text[i + 2:end])
            word.input = ch == "<"
            i = end
        elif ch in "<>" or ch == "&" and after == ">":
            if word is not None and word.text.isdigit():
                word = None  # the 2 of 2>file
            end_word()
            redirect = "<" if ch == "<" else ">"
            while text[i + 1:i + 2] and text[i + 1] in "<>&|":
                i += 1
        elif ch == "|" and after != "|":
            i += after == "&"
            end_command(piped=True)
        elif ch in ";|&\n()":
            i += after == ch and ch in "|&;"
            end_command(piped=False)
        elif ch.isspace():
            end_word()
        else:
            word = word or _Word()
            word.text += ch
        i += 1
    end_command(piped=False)
    return out


def _base(word):
    return word.text.rsplit("/", 1)[-1]


def _bare(words):
    """``words`` without leading keywords and assignments: ``do X=1 ps`` is ``ps``."""
    i = 0
    while i < len(words) and (words[i].text in _KEYWORDS or _ASSIGNMENT.match(words[i].text)):
        i += 1
    return words[i:]


def _unwrapped(words):
    """The command that the wrapper ``words`` starts with runs, maybe no words."""
    short, long = _WRAPPERS[_base(words[0])]
    durations = _base(words[0]) == "timeout"
    i = 1
    while i < len(words):
        text = words[i].text
        i += 1
        if text == "--":
            break
        if text.startswith("--"):
            i += text[2:] in long
        elif text.startswith("-") and len(text) > 1:
            value = next((j for j, c in enumerate(text) if j and c in short), None)
            i += value == len(text) - 1  # -n 1, where -n1 has it joined
        elif durations:
            durations = False
        elif not _ASSIGNMENT.match(text):
            i -= 1
            break
    inner = [w for w in words[i:] if not w.input]
    return inner and inner + [w for w in words if w.input]


def _feed_loops(pipelines):
    """Give ``while read x; do ...; done < <(...)`` its input where it is read."""
    loops = []
    for words in (words for pipeline in pipelines for words in pipeline):
        for i, w in enumerate(words):
            if w.text in ("while", "until", "for", "select"):
                loops.append(words)
            elif w.text == "done" and loops:
                loops.pop().extend(w for w in words[i:] if w.input)
            elif w.text in _KEYWORDS:
                continue
            break
    return pipelines


def _ps_columns(words):
    """The columns that ``ps -o`` or ``ps -f`` prints, by name."""
    columns, full = [], False
    for i, w in enumerate(words[1:], 1):
        # Only letters without a value may come before the o: -C mongo has none.
        m = re.match(r"--format(?:=|$)|-[aAdefFHjlLmNTwy]*o|[aefglruwxST]*o$", w.text)
        if m:
            value = w.text[m.end():] or (words[i + 1].text if i + 1 < len(words) else "")
            columns += [re.split("[=:]", c)[0] for c in re.split(r"[,\s]+", value) if c]
        full = full or bool(re.fullmatch(r"-[aAdeHLNTwpu]*[fF][aAdeHLNTwpu]*\d*", w.text))
    return columns or (["uid", "pid", "ppid"] if full else [])


def _awk_columns(words, columns):
    """Which columns are left of ``columns`` after ``awk``."""
    if len(columns) < 2:
        return columns
    if any(w.text.startswith("-F") for w in words):
        return ()
    program = " ".join(w.text for w in words[1:])
    printed = " ".join(re.findall(r"\bprintf?\b([^;}|]*)", program))
    if not printed.strip():
        return columns  # only picks lines
    left = ()
    for field in re.findall(r"\$(\d+|NF)", printed):
        n = len(columns) if field == "NF" else int(field)
        left += columns[n - 1:n] or (False,) if n else columns
    return left


def _is_me(users):
    """Whether a ``-u`` value such as ``me``, ``1000`` or ``$USER`` is this user."""
    me = {getpass.getuser(), str(os.getuid()) if hasattr(os, "getuid") else ""}
    return bool(me & set(users.split(","))) or bool(
        re.search(r"\$\{?(USER|LOGNAME|E?UID)\b|\bid\s+-\w+\s*[)`]|whoami", users))


def _picks_manager(name, args):
    """Whether pkill, pgrep, killall or pidof with ``args`` picks the manager."""
    takes_value, narrows = _PICKERS[name]
    flags, users, patterns = set(), [], []
    args = list(args)

    def value_of(joined):
        return joined or (args.pop(0).text if args else "")

    while args:
        word = args.pop(0)
        text = word.text
        if text == "--":
            patterns += args
            break
        if _SIGNAL_OPTION.fullmatch(text):
            if text == "-0":
                return False
        elif text.startswith("--"):
            key, _, joined = text[2:].partition("=")
            meaning = _LONG_OPTIONS.get(key, "")
            if meaning == "narrow":
                return False
            if meaning == "u":
                users.append(value_of(joined))
            elif meaning == "signal":
                if value_of(joined) == "0":
                    return False
            else:
                flags.add(meaning)
        elif text.startswith("-") and len(text) > 1:
            for j, flag in enumerate(text[1:], 2):
                if flag in narrows:
                    return False
                if flag not in takes_value:
                    flags.add(flag)
                    continue
                value = value_of(text[j:])
                if flag in "uU":
                    users.append(value)
                elif flag == "s" and value == "0":
                    return False
                break
        else:
            patterns.append(word)

    if users and not any(_is_me(u) for u in users):
        return False
    if not patterns:
        return bool(users)
    known = [p.text for p in patterns if not p.parts]
    if name == "pidof" or name == "killall" and "r" not in flags:
        return any(p.rsplit("/", 1)[-1] == _MANAGER_COMM for p in known)
    inverse = "v" in flags and name != "killall"  # there it is --verbose
    target = _MANAGER_CMDLINE if "f" in flags and name != "killall" else _MANAGER_COMM
    for pattern in known:
        try:
            rx = re.compile(pattern, re.I if "i" in flags else 0)
        except re.error:
            continue
        if bool(rx.fullmatch(target) if "x" in flags else rx.search(target)) != inverse:
            return True
    return False


def _is_manager_pid(pid):
    """Whether ``pid`` is a systemd right now, as a parent pid that an earlier
    command looked up would be."""
    try:
        with open(f"/proc/{int(pid)}/comm", encoding="utf-8") as fh:
            return fh.read().strip() == _MANAGER_COMM
    except (OSError, ValueError):
        return False


class _KillCheck:
    """Follows a looked-up parent pid through one command, in reading order.

    A value is a tuple with one bool per column: whether that column holds a
    parent pid. Following columns keeps ordinary cleanup allowed, such as
    `ps -eo pid,ppid | awk '$2==1{print $1}' | xargs kill`, which finds orphans
    and kills them by their own pid. An empty tuple is a value nothing is known of.
    """

    def __init__(self, values):
        self.values = dict(values)  # variable -> value

    def blocks(self, text):
        """Whether running ``text`` could end the user's service manager."""
        return any(self._pipeline_blocks(p) for p in _feed_loops(_pipelines(text)))

    def _nested_blocks(self, text, extra=()):
        return _KillCheck({**self.values, **dict(extra)}).blocks(text)

    # -- where a parent pid is --

    def _value(self, word):
        """What the shell fills in in ``word``."""
        value = ()
        for part in word.parts:
            if isinstance(part, str):
                got = next(filter(any, map(self._printed, _pipelines(part))), ())
            else:
                name, operator = part
                got = self.values.get(name, ())
                if len(got) > 1 and operator.startswith("%%"):
                    got = got[:1]  # ${line%% *}
                elif len(got) > 1 and operator.startswith("##"):
                    got = got[-1:]
                elif len(got) > 1 and re.match(r"[%#]|:\d", operator):
                    got = ()
            value += got or (False,)
        return value

    def _holds_parent(self, word):
        return any(self._value(word))

    def _redirected(self, words):
        """The value of a file or text that a command reads, None without one."""
        for w in words:
            if re.fullmatch(r"/proc/[^/]+/stat", w.text):
                return _PROC_STAT
            if w.input:
                return self._value(w)
        return None

    def _input(self, words, before):
        """What a command reads, with the commands piped into it in ``before``."""
        value = self._redirected(words)
        return self._printed(before) if value is None else value

    def _printed(self, pipeline):
        """The value of what a pipeline prints."""
        value, picked = (), False
        proc_status = any(re.search(r"/proc/.*status", w.text) for c in pipeline for w in c)
        for words in map(_bare, pipeline):
            redirected = self._redirected(words)
            if redirected is not None:
                value = redirected
            xargs = False
            while words and _base(words[0]) in _WRAPPERS:
                xargs = xargs or _base(words[0]) == "xargs"
                words = _unwrapped(words)
            name = _base(words[0]) if words else ""
            if xargs and name in ("", "echo", "printf"):
                continue  # prints what it reads
            if name == "ps":
                value, picked = tuple(c == "ppid" for c in _ps_columns(words)), False
            elif name in ("pgrep", "pidof"):
                picked = _picks_manager(name, words[1:])
                value = (picked,)
            elif proc_status and any("PPid" in w.text for w in words):
                value = (True,)
            elif name in ("echo", "printf"):
                shown = [w for w in words[1:] if not re.match(r"-[neE]+$", w.text)]
                value = sum((self._value(w) or (False,) for w in shown[name == "printf":]), ())
            elif picked and name in ("grep", "awk"):
                value = ()  # a wide pgrep, narrowed here
            elif name == "awk":
                value = _awk_columns(words, value)
            elif name == "sed" and not any(re.search(r"\.\*|\[\^|\\\d", w.text) for w in words):
                pass  # only strips spaces or picks lines
            elif name == "cut" and value == _PROC_STAT:  # ps pads its columns, this does not
                value = (any(re.fullmatch(r"(-f|--fields=)?4", w.text) for w in words),)
            elif not (name in _FILTERS or name in ("sed", "cut") and len(value) == 1):
                value = ()
        return value

    def _assign_words(self, words):
        for w in words:
            m = _ASSIGNMENT.match(w.text)
            if m and m.group(1) != "PPID":  # the shell keeps that one read-only
                old = self.values.get(m.group(1), ()) if "+=" in m.group() else ()
                self.values[m.group(1)] = old + self._value(w)

    def _read(self, args, value):
        """``read a b``: a column for each name, and the last takes the rest."""
        names, takes_value = [], False
        for w in args:
            if takes_value or w.input:
                takes_value = False
            elif w.text.startswith("-"):
                takes_value = bool(re.fullmatch(r"-[ers]*[dinNptu]", w.text))
            else:
                names.append(w.text)
        for i, name in enumerate(names):
            self.values[name] = value[i:] if i == len(names) - 1 else value[i:i + 1]

    # -- what is done with it --

    def _pipeline_blocks(self, pipeline):
        for i, words in enumerate(pipeline):
            if any(self._nested_blocks(c) for w in words for c in w.commands):
                return True
            command = _bare(words)
            self._assign_words(words[:len(words) - len(command)])
            if command and self._command_blocks(command, pipeline[:i]):
                return True
        return False

    def _command_blocks(self, words, before):
        """One command, with the commands piped into it in ``before``."""
        name, args = _base(words[0]), words[1:]
        if name in _WRAPPERS:
            inner = _unwrapped(words)
            if not inner:
                return False
            if name == "xargs" and self._xargs_blocks(words, inner, before):
                return True
            return self._command_blocks(inner, before)
        if name in ("local", "export", "declare", "readonly", "typeset"):
            self._assign_words(args)
        elif name == "for" and len(args) > 2 and args[1].text == "in":
            values = (self._value(w) for w in args[2:] if not w.input)
            self.values[args[0].text] = next(filter(any, values), ())
        elif name == "read":
            self._read(args, self._input(args, before))
        elif name in _SHELLS:
            for option, script in zip(args, args[1:]):
                if re.fullmatch(r"-[a-z]*c", option.text):
                    return self._nested_blocks(script.text)
        elif name == "eval":
            return self._nested_blocks(" ".join(w.text for w in args))
        elif name == "trap":
            return any(self._nested_blocks(w.text) for w in args[:2])
        elif name == "kill":
            return self._kill_blocks(args)
        elif name in ("pkill", "killall"):
            return _picks_manager(name, args)
        elif name == "systemctl":
            texts = {w.text for w in args}
            return "--user" in texts and ("exit" in texts or (
                "exit.target" in texts and bool(texts & {"start", "restart", "isolate"})))
        elif name == "loginctl":
            return any(w.text in ("terminate-user", "kill-user") for w in args)
        return False

    def _xargs_blocks(self, words, inner, before):
        """``xargs kill`` or ``xargs sh -c '... kill'`` that is fed a parent pid."""
        value = self._input(words, before)
        while _base(inner[0]) in _WRAPPERS and _unwrapped(inner):
            inner = _unwrapped(inner)
        if not any(value):
            return False
        if _base(inner[0]) == "kill":
            return not (len(inner) > 1 and inner[1].text == "-0")
        # The script gets the pid where {} is, or whatever -I names, or as an argument.
        named = re.search(r" -I ?(\S+)", " ".join(w.text for w in words))
        marker = named.group(1) if named else "{}"
        fed = {"xargs": value, "@": value, "0": value[:1], "1": value[-1:]}
        return _base(inner[0]) in _SHELLS and any(
            self._nested_blocks(w.text.replace(marker, "${xargs}"), fed) for w in inner[1:])

    def _kill_blocks(self, args):
        """A parent pid, everything (-1), or the manager's own pid or group."""
        signal, targets = "", args
        if args and args[0].text in ("-s", "-n", "--signal"):
            signal, targets = args[1].text if len(args) > 1 else "", args[2:]
        elif args and re.match(r"-[^-]", args[0].text):
            signal, targets = args[0].text[1:], args[1:]
        if signal in ("0", "l", "L"):
            return False
        for w in targets:
            if w.input:
                continue
            if w.text == "-1" or self._holds_parent(w):
                return True
            m = re.fullmatch(r"-?(\d+)", w.text)
            if m and _is_manager_pid(m.group(1)):
                return True
        return False


def _kills_manager(command):
    if not re.search(r"kill|systemctl|loginctl", command):
        return False
    try:
        return _KillCheck({"PPID": (True,)}).blocks(_drop_heredocs(command))
    except Exception:
        return False  # a bug here must not stop ordinary work or the other checks


def _evaluate_bash(command, worktree_path, repo_path):
    if _kills_manager(command):
        return MANAGER_REASON
    if _is_self_worktree_remove(command, worktree_path):
        return (
            "Refusing to `git worktree remove` the current worktree — "
            "that would delete your CWD mid-run. If you really want this "
            "session ended, ask the user to use the bot's Discard button."
        )
    if _is_against_main_repo_bash(command, repo_path, worktree_path):
        return (
            f"Refusing destructive operation against the main repo at "
            f"`{repo_path}`. The main repo must not be touched so parallel "
            f"builds on it aren't disrupted. Operate inside the worktree at "
            f"`{worktree_path}` instead. Reading it with `git -C` is fine: "
            f"log, show, status, diff, rev-parse, ls-files, blame, grep, "
            f"`branch --list`, `worktree list`."
        )
    return None


def _evaluate_file_edit(tool_name, file_path, worktree_path, repo_path):
    if not file_path:
        return None
    if worktree_path and _path_eq_or_under(file_path, worktree_path):
        return None
    if repo_path and _path_eq_or_under(file_path, repo_path):
        return (
            f"Refusing {tool_name} on `{file_path}` — that path is in the "
            f"main repo (`{repo_path}`), not the worktree (`{worktree_path}`). "
            f"This usually means the session resumed planning context that "
            f"referenced main-repo paths. Re-target the edit to the equivalent "
            f"path inside the worktree instead."
        )
    return None


def _extract_paths_from_input(tool_name, tool_input):
    paths = []
    if tool_name in ("Edit", "Write", "MultiEdit"):
        fp = tool_input.get("file_path")
        if isinstance(fp, str) and fp:
            paths.append(fp)
    elif tool_name == "NotebookEdit":
        np = tool_input.get("notebook_path")
        if isinstance(np, str) and np:
            paths.append(np)
    return paths


def main():
    kills_only = sys.argv[1:] == ["--kills-only"]
    if kills_only:
        worktree_path = repo_path = ""
    elif len(sys.argv) >= 3:
        worktree_path = sys.argv[1]
        repo_path = sys.argv[2]
    else:
        worktree_path = os.environ.get("CLAUDE_BOT_WORKTREE", "")
        repo_path = os.environ.get("CLAUDE_BOT_REPO_PATH", "")

    if not kills_only and (not worktree_path or not repo_path):
        _allow()

    try:
        envelope = json.load(sys.stdin)
    except Exception:
        _allow()

    tool_name = envelope.get("tool_name", "")
    tool_input = envelope.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        _allow()

    if tool_name == "Bash":
        command = tool_input.get("command", "")
        if not isinstance(command, str) or not command.strip():
            _allow()
        reason = _evaluate_bash(command, worktree_path, repo_path)
        if reason:
            _block(reason)
        _allow()

    if tool_name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        for path in _extract_paths_from_input(tool_name, tool_input):
            reason = _evaluate_file_edit(tool_name, path, worktree_path, repo_path)
            if reason:
                _block(reason)
        _allow()

    _allow()


if __name__ == "__main__":
    main()
