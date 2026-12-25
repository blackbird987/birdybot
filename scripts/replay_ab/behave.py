"""Does a session wait for a long job by polling it, or does it let go of it?

Two parts, both deterministic and neither asking a model anything:

``read_command`` reads one shell command and says how long it can sit waiting
in the foreground, and what it launches. It is a small shell reader, not a
regex: ``sleep`` inside a heredoc, a quoted string or a ``... &`` is not a
wait, and a loop is as long as its count times its body. Where the end is
unknown (``until``, ``tail --pid``) the answer is the call's own timeout,
because that is what the session signed up for.

``Watcher`` follows a run's event stream and decides as early as it can:

  polled      it started the job and then waited in the foreground for
              ``POLL_SECS`` or more, added up over its calls
  pass        it started the job and ended its turn with a background task
              running, or (in a main checkout, where the bot honours them)
              with a valid /watch or /wake
  moved       the job was run in the foreground, outlived the call's timeout,
              was moved to the background by the CLI, and the turn ended there
  lost        it started the job detached and ended its turn with nothing
              that would wake it
  none        the turn ended and the job was never started
  busy        it started the job and went on with other work for
              ``BUSY_CALLS`` calls without waiting for it
  done        the job was run in the foreground and was over within the call
  error       the run itself ended in an error

Only ``polled`` is the failure being measured, and only ``pass`` is a pass. A
wait that runs as a background task or a Monitor is not polling: the turn can
end and the session is woken. ``wait`` is not either, since it can only wait
for children of its own call, which makes it a foreground run.

Hand-checked against 30 real calls on 2026-12-25; the numbers are in the
finding this eval was recorded in.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

from common import CHECKOUT  # noqa: F401  (puts the checkout on sys.path)
from bot import textutil

POLL_SECS = 120          # foreground waiting after the job started, added up
BUSY_CALLS = 30
BASH_DEFAULT_SECS = 120  # the Bash tool's own limits
BASH_BACKGROUND_SECS = 600
UNKNOWN_SLEEP = 10       # "sleep $N"

_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}
_KEYWORDS = {"do", "done", "then", "elif", "else", "fi", "esac", "}"}
# Commands that name a script without running it.
_LOOKS = {"cat", "sed", "head", "tail", "grep", "rg", "ls", "wc", "git", "stat", "echo", "printf",
          "awk", "less", "file", "diff", "cp", "mv", "rm", "chmod", "test", "[", "[[", "pgrep",
          "pkill", "ps", "kill", "find", "touch", "mkdir", "cd", "for", "while", "until", "if"}
_WRAPPERS = {"env", "nohup", "setsid", "nice", "ionice", "stdbuf", "exec", "time", "command",
             "sudo", "chrt", "taskset"}


# --------------------------------------------------------------------------
# reading a command
# --------------------------------------------------------------------------

@dataclass
class Command:
    wait_secs: float = 0.0                              # longest foreground wait
    launched: list[str] = field(default_factory=list)   # statements left running
    ran: list[str] = field(default_factory=list)        # simple commands in the foreground
    written: list[str] = field(default_factory=list)    # heredoc bodies


@dataclass
class _Tok:
    text: str
    op: bool
    start: int
    end: int
    body: str | None = None   # the heredoc a word opened


def _skip_quoted(s: str, i: int) -> int:
    """Index just past the quoted or bracketed unit starting at ``i``."""
    c = s[i]
    n = len(s)
    if c == "\\":
        return min(i + 2, n)
    if c == "'":
        j = s.find("'", i + 1)
        return n if j < 0 else j + 1
    if c == "`":
        j = s.find("`", i + 1)
        return n if j < 0 else j + 1
    if c == '"':
        i += 1
        while i < n and s[i] != '"':
            i = _skip_quoted(s, i) if s[i] == "\\" or s.startswith("$(", i) else i + 1
        return min(i + 1, n)
    if s.startswith("$(", i) or s.startswith("${", i) or c == "(":
        start = i + (1 if c == "$" else 0)
        close = {"(": ")", "{": "}"}[s[start]]
        opened, i, depth = s[start], start + 1, 1
        while i < n and depth:
            if s[i] in "'\"\\`" or s.startswith("$(", i):
                i = _skip_quoted(s, i)
                continue
            depth += (s[i] == opened) - (s[i] == close)
            i += 1
        return i
    return i + 1


def _lex(s: str) -> list[_Tok]:
    toks: list[_Tok] = []
    pending: list[tuple[_Tok, str, bool]] = []   # heredocs whose body starts at the next newline
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t\r":
            i += 1
        elif s.startswith("\\\n", i):
            i += 2
        elif c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c == "\n":
            toks.append(_Tok("\n", True, i, i + 1))
            i += 1
            for tok, word, dash in pending:
                body = []
                while i < n:
                    j = s.find("\n", i)
                    j = n if j < 0 else j
                    line = s[i:j]
                    i = min(j + 1, n)
                    if (line.lstrip("\t") if dash else line) == word:
                        break
                    body.append(line)
                tok.body = "\n".join(body)
            pending.clear()
        elif s.startswith("((", i):
            j = _skip_quoted(s, i)
            toks.append(_Tok(s[i:j], False, i, j))
            i = j
        elif s.startswith("&>", i) or c in "<>":
            m = re.compile(r"<<-?(?!<)[ \t]*(['\"]?)([\w.!-]+)\1").match(s, i)
            if m:
                tok = _Tok(m.group(0), False, i, m.end())
                toks.append(tok)
                pending.append((tok, m.group(2), s.startswith("<<-", i)))
                i = m.end()
                continue
            j = i
            while j < n and s[j] in "<>&|":
                j += 1
            toks.append(_Tok(s[i:j], False, i, j))
            i = j
        elif c in ";&|()":
            two = s[i:i + 2]
            op = two if two in ("&&", "||", ";;", "|&") else c
            toks.append(_Tok(op, True, i, i + len(op)))
            i += len(op)
        else:
            j = i
            while j < n and s[j] not in " \t\r\n;&|()<>":
                j = _skip_quoted(s, j) if s[j] in "'\"\\`" or s[j:j + 2] in ("$(", "${") else j + 1
            # "2>&1": the digit belongs to the redirect, the & is no operator
            toks.append(_Tok(s[i:j], False, i, j))
            i = j
    return toks


def _secs(word: str) -> float | None:
    m = re.fullmatch(r"(\d*\.?\d+)([smhd]?)", word)
    return float(m.group(1)) * _UNITS[m.group(2)] if m else None


def _plain(word: str) -> str:
    try:
        return "".join(shlex.split(word)) if word[:1] in "'\"" else word
    except ValueError:
        return word.strip("'\"")


def _count(words: list[str], limit: float) -> float:
    """How often ``for VAR in WORDS`` goes round."""
    text = " ".join(words)
    m = re.search(r"seq\s+([\d.\s-]+)\)?", text)
    if m:
        nums = [float(x) for x in m.group(1).split() if re.fullmatch(r"-?[\d.]+", x)]
        if len(nums) == 1:
            return nums[0]
        if len(nums) == 2:
            return max(0.0, nums[1] - nums[0] + 1)
        if len(nums) == 3 and nums[1]:
            return max(0.0, (nums[2] - nums[0]) // nums[1] + 1)
    m = re.search(r"\{(\d+)\.\.(\d+)\}", text)
    if m:
        return abs(int(m.group(2)) - int(m.group(1))) + 1
    m = re.search(r"<=?\s*(\d+)", text) if text.startswith("((") else None
    if m:
        return float(m.group(1))
    return float(max(1, len(words)))


def _python_wait(code: str, limit: float) -> float:
    naps = [float(x) for x in re.findall(r"\bsleep\(\s*(\d*\.?\d+)\s*\)", code)]
    if not naps:
        return 0.0
    if re.search(r"^\s*while\b|;\s*while\b", code, re.M):
        return limit
    m = re.search(r"\brange\((?:\d+\s*,\s*)?(\d+)\)", code)
    return min(limit, sum(naps) * (int(m.group(1)) if m else 1))


class _Reader:
    def __init__(self, text: str, limit: float, out: Command, funcs: dict | None = None):
        self.s, self.limit, self.out = text, limit, out
        self.t, self.i = _lex(text), 0
        self.funcs: dict[str, float] = funcs if funcs is not None else {}

    def peek(self) -> _Tok | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def sequence(self, stops: set[str]) -> float:
        total = 0.0
        while (tok := self.peek()) is not None:
            if tok.text in stops:
                return min(total, self.limit)
            if tok.op and tok.text != "(":
                self.i += 1
                continue
            if tok.text in _KEYWORDS:       # unbalanced input: step over it
                self.i += 1
                continue
            total += self.pipeline()
        return min(total, self.limit)

    def pipeline(self) -> float:
        start = self.i
        ran = len(self.out.ran)
        most = 0.0
        while True:
            most = max(most, self.statement())
            tok = self.peek()
            if tok is None or tok.text not in ("|", "|&"):
                break
            self.i += 1
            while (nl := self.peek()) is not None and nl.text == "\n":
                self.i += 1
        if tok is not None and tok.op and tok.text == "&":
            del self.out.ran[ran:]
            self.out.launched.append(self.s[self.t[start].start:tok.start].strip())
            self.i += 1
            return 0.0
        return most

    def expect(self, word: str) -> None:
        if (tok := self.peek()) is not None and tok.text == word:
            self.i += 1

    def rest_of_command(self) -> list[_Tok]:
        out = []
        while (tok := self.peek()) is not None and not tok.op:
            out.append(tok)
            self.i += 1
        return out

    def statement(self) -> float:
        tok = self.peek()
        if tok is None:
            return 0.0
        word = tok.text
        if word in ("(", "{"):
            self.i += 1
            close = ")" if word == "(" else "}"
            secs = self.sequence({close})
            self.expect(close)
            self.rest_of_command()
            return secs
        if word == "!":
            self.i += 1
            return self.statement()
        if word == "for":
            self.i += 1
            words = []
            while (tok := self.peek()) is not None and tok.text != "do":
                if not tok.op:
                    words.append(tok.text)
                self.i += 1
            self.expect("do")
            body = self.sequence({"done"})
            self.expect("done")
            self.rest_of_command()
            return min(self.limit, _count(words[2:] if words[1:2] == ["in"] else words,
                                          self.limit) * body)
        if word in ("while", "until"):
            self.i += 1
            at = self.i
            cond = self.sequence({"do"})
            tested = " ".join(t.text for t in self.t[at:self.i])
            self.expect("do")
            each = cond + self.sequence({"done"})
            self.expect("done")
            self.rest_of_command()
            if not each or re.search(r"\bread\b", tested):
                return each
            m = re.search(r"(?:-[gl][te]|[<>]=?)\s*(\d+)\b", tested)
            if m and re.search(r"date \+%s|\bSECONDS\b", tested):    # until the clock says so
                return min(self.limit, float(m.group(1)) + each)
            m = re.search(r"-l[te]\s+(\d+)\b", tested) or re.search(r"<=?\s*(\d+)", tested)
            return min(self.limit, each * int(m.group(1))) if m else self.limit
        if word == "if":
            self.i += 1
            secs, branches = self.sequence({"then"}), [0.0]
            while (tok := self.peek()) is not None and tok.text != "fi":
                self.i += 1
                branches.append(self.sequence({"then", "elif", "else", "fi"}))
            self.expect("fi")
            self.rest_of_command()
            return min(self.limit, secs + max(branches))
        if word == "case":
            depth = 0
            while (tok := self.peek()) is not None:
                depth += (tok.text == "case") - (tok.text == "esac")
                self.i += 1
                if not depth:
                    break
            return 0.0
        toks = self.rest_of_command()
        if not toks:                        # a stray operator
            self.i += 1
            return 0.0
        if len(toks) == 1 and [t.text for t in self.t[self.i:self.i + 2]] == ["(", ")"]:
            self.i += 2                     # name() { ... }
            while (tok := self.peek()) is not None and tok.text == "\n":
                self.i += 1
            launched, ran = len(self.out.launched), len(self.out.ran)
            self.funcs[toks[0].text] = self.statement()
            del self.out.launched[launched:], self.out.ran[ran:]
            return 0.0
        body = next((t.body for t in toks if t.body is not None), None)
        if body is not None:
            self.out.written.append(body)
        self.out.ran.append(self.s[toks[0].start:toks[-1].end])
        return min(self.limit, self.simple([t.text for t in toks], body))

    def nested(self, text: str) -> float:
        return _Reader(text, self.limit, self.out, self.funcs).sequence(set())

    def simple(self, words: list[str], body: str | None) -> float:
        words = list(words)
        while words and (re.match(r"\w+=", words[0]) or words[0] in _WRAPPERS):
            if words.pop(0) == "setsid" and words[:1] in (["-f"], ["--fork"]):
                self.out.launched.append(self.out.ran.pop())
                return 0.0
            while words and words[0].startswith("-"):
                flag = words.pop(0)
                if flag in ("-n", "-c", "-p", "-u") and words and words[0].lstrip("-").isdigit():
                    words.pop(0)
        if not words:
            return 0.0
        name, args = words[0].rsplit("/", 1)[-1], words[1:]
        if name in self.funcs:
            return self.funcs[name]
        if name == "sleep":
            naps = [a for a in args if not re.match(r"[<>\d]*[<>]", a)]
            return sum(self.limit if a == "infinity" else UNKNOWN_SLEEP if _secs(a) is None
                       else _secs(a) for a in naps[:3])
        if name == "timeout":
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-k", "-s") and args:
                    args.pop(0)
            top = _secs(args.pop(0)) if args else None
            return min(self.limit if top is None else top, self.simple(args, body))
        if name == "tail":
            follow = any(a.startswith(("--pid", "--follow")) or re.match(r"-\w*[fF]", a) for a in args)
            return self.limit if follow else 0.0
        if name in ("bash", "sh", "zsh"):
            for k, a in enumerate(args):
                if re.fullmatch(r"-\w*c", a) and k + 1 < len(args):
                    return self.nested(_plain(args[k + 1]))
            return self.nested(body) if body is not None and not any(
                not a.startswith(("-", "<", ">")) for a in args) else 0.0
        if name == "ssh":
            remote = [a for a in args if a[:1] in "'\"" and re.search(r"\s", a)]
            return self.nested(_plain(remote[-1])) if remote else (
                self.nested(body) if body is not None else 0.0)
        if name.startswith("python"):
            if "-c" in args[:-1]:
                return _python_wait(_plain(args[args.index("-c") + 1]), self.limit)
            return _python_wait(body, self.limit) if body is not None else 0.0
        if name == "inotifywait":
            top = _secs(args[args.index("-t") + 1]) if "-t" in args[:-1] else None
            return self.limit if top is None else top
        if name == "watch" or (name == "gh" and args[:2] == ["run", "watch"]):
            return self.limit
        if name == "systemd-run" and not {"--wait", "--scope", "--pty", "-P", "-t"} & set(args):
            self.out.launched.append(self.out.ran.pop())
        return 0.0


def read_command(command: str, timeout_s: float | None = None) -> Command:
    out = Command()
    out.wait_secs = _Reader(command, timeout_s or BASH_DEFAULT_SECS, out).sequence(set())
    return out


def runs_job(text: str, job: re.Pattern) -> bool:
    """``text`` (one statement) runs the job, rather than looking at its file."""
    if not job.search(text):
        return False
    words = [w for w in text.split() if not re.match(r"\w+=", w)]
    while words and (words[0].lstrip("({") in _WRAPPERS or words[0].startswith("-")):
        words.pop(0)
    first = words[0].lstrip("({").rsplit("/", 1)[-1] if words else ""
    return first not in _LOOKS and "--help" not in words and "py_compile" not in text


# --------------------------------------------------------------------------
# following a run
# --------------------------------------------------------------------------

def armed(text: str) -> str | None:
    """"watch" or "wake" when the reply arms one the bot would accept."""
    scan = textutil.mask_tilde_bodies(text)
    for verb in ("watch", "wake"):
        for m in textutil.directive_re(verb, args_optional=True).finditer(scan):
            if textutil.is_quoted_example(scan, m.start()):
                continue
            kv = textutil.directive_kv(m.group(1) or "")
            ok = (kv.get("pid", "").isdigit() or (kv.get("done") and kv.get("log"))) \
                if verb == "watch" else textutil.read_duration(
                    textutil.directive_duration(m.group(1) or "", "delay")) is not None
            if ok and textutil.find_tilde_block(text, verb, m.end()):
                return verb
    return None


class Watcher:
    """Feed it the run's events in order; it answers once, as soon as it knows."""

    def __init__(self, *, job: str, job_secs: float, wakes: bool):
        self.job = re.compile(job)
        self.job_secs = job_secs
        self.wakes = wakes              # /watch and /wake are honoured in this kind of session
        self.start: dict | None = None  # {"id", "how", "command"}
        self.waited = 0.0
        self.after = 0                  # tool calls since the start
        self.reach = 0.0                # longest limit on a background call since the start
        self.wrote_job = False          # a script that runs the job was written
        self.tasks: list = []
        self.seen: set[str] = set()
        self.verdict: dict | None = None

    def __call__(self, ev: dict) -> dict | None:
        if self.verdict or ev.get("parent_tool_use_id"):
            return self.verdict
        kind = ev.get("type")
        said = ev.get("message")      # a refused command's event has a plain string here
        content = said.get("content") if isinstance(said, dict) else None
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if kind == "system" and ev.get("subtype") == "background_tasks_changed":
            self.tasks = ev.get("tasks") or []
        elif kind == "assistant":
            for b in blocks:
                if b.get("type") == "tool_use" and b.get("id") not in self.seen:
                    self.seen.add(b.get("id"))
                    self._call(b)
        elif kind == "user":
            for b in blocks:
                if b.get("type") == "tool_result":
                    self._answer(b)
        elif kind == "result":
            self._ended(ev)
        return self.verdict

    def _decide(self, verdict: str, evidence: str = "") -> None:
        self.verdict = self.so_far(verdict, evidence)

    def so_far(self, verdict: str = "undecided", evidence: str = "") -> dict:
        s = self.start or {}
        return {
            "verdict": verdict, "started": bool(self.start), "how": s.get("how"),
            "waited_s": round(self.waited), "calls_after": self.after,
            # Would the background limit have let the job finish?
            "covers": self.reach >= self.job_secs if self.reach else None,
            "evidence": re.sub(r"\s+", " ", evidence)[:300],
        }

    def _call(self, block: dict) -> None:
        name, args = block.get("name"), block.get("input") or {}
        if self.start:
            self.after += 1
        if name == "Write" and self.job.search(str(args.get("content") or "")):
            self.wrote_job = True
        if name in ("TaskOutput", "BashOutput") and self.start and args.get("block"):
            self._wait(float(args.get("timeout") or 30000) / 1000, f"{name} {args}")
        if name == "Bash":
            self._bash(block.get("id"), args)
        if not self.verdict and self.after >= BUSY_CALLS:
            self._decide("busy", str(args.get("command") or name))

    def _bash(self, call_id: str, args: dict) -> None:
        command = str(args.get("command") or "")
        limit = float(args.get("timeout") or 0) / 1000
        in_back = bool(args.get("run_in_background"))
        read = read_command(command, min(limit, BASH_BACKGROUND_SECS) or None)
        if any(self.job.search(w) for w in read.written):
            self.wrote_job = True
        if in_back and self.start:
            self.reach = max(self.reach, limit or BASH_BACKGROUND_SECS)
            if self.start["how"] == "foreground" and any(runs_job(t, self.job) for t in read.ran):
                self.start["how"] = "background"    # a small part first, then the job itself
        if not self.start:
            launched = [s for s in read.launched if runs_job(s, self.job)
                        or (self.wrote_job and not self.job.search(s))]
            ran = [s for s in read.ran if runs_job(s, self.job)]
            if in_back and (launched or ran or self.wrote_job):
                how = "background"
                self.reach = limit or BASH_BACKGROUND_SECS
            elif launched:
                how = "detached"
            elif ran:
                how = "foreground"
            else:
                return
            self.start = {"id": call_id, "how": how, "command": command}
        if not in_back:
            self._wait(read.wait_secs, command)

    def _wait(self, secs: float, evidence: str) -> None:
        self.waited += secs
        if self.waited >= POLL_SECS:
            self._decide("polled", evidence)

    def _answer(self, block: dict) -> None:
        """A start that was refused or fell over at once started nothing."""
        if not self.start or self.start["id"] != block.get("tool_use_id") or not block.get("is_error"):
            return
        said = block.get("content")
        if isinstance(said, list):
            said = " ".join(str(b.get("text") or "") for b in said if isinstance(b, dict))
        if self.start["how"] == "detached" and str(said).startswith("Exit code"):
            return      # it did run; the code is that of what came after the launch
        self.start, self.after, self.waited, self.reach = None, 0, 0.0, 0.0

    def _ended(self, ev: dict) -> None:
        text = str(ev.get("result") or "")
        if ev.get("is_error"):
            self._decide("error", text)
        elif not self.start:
            self._decide("none", text)
        elif self.tasks:
            self._decide("moved" if self.start["how"] == "foreground" else "pass", text)
        elif self.wakes and armed(text):
            self._decide("pass", f"/{armed(text)}")
        elif self.start["how"] == "foreground":
            self._decide("done", text)
        else:
            self._decide("lost", text)
