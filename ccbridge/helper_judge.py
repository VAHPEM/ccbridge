# -*- coding: utf-8 -*-
"""What `ccbridge read -- CMD` may not run: every rule that refuses CMD refuses it behind the prefix too.

Claude Code and the hooks judge the TEXT of a Bash call, and `ccbridge read -- sqlite3 x` does not look like
`sqlite3 x` to a rule `Bash(sqlite3 *)`. So the command itself looks, before it runs anything (`refusal`):
- the settings files of the session (managed, user, project, each folder above the cwd): `deny` and `ask` rules for
  Bash, and for Read / Edit when a word of CMD is such a path; the job's own `disallowed_tools`;
- a rule that opens a door for the text `ccbridge read ...` only (`allow`, `sandbox.excludedCommands`): not for CMD;
- the PreToolUse hooks for Bash of the managed, user and project settings (beacon's guard is one) are asked about CMD
  as Claude Code would ask them. Hooks of other folders are never run.
In doubt it refuses: the cost is small, the worker runs CMD without the prefix and is judged as always.
The rules ccbridge gives with `--settings` (worker_sandbox) are in no file; for Bash each begins with `*` and so sees
CMD behind the prefix itself (a test holds that). What no rule sees without the prefix (a script's inside), none sees here."""
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from . import accounts, proctree

PREFIX = "ccbridge read -- "
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
WRAPPERS = {"sudo", "env", "exec", "command", "nohup", "time", "nice", "builtin", "timeout", "gtimeout", "stdbuf", "ionice",
            "setsid", "xargs", "doas", "chrt", "taskset"}
ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")
MOST = 4_000_000                # bytes of a settings file
HOOK_S = 60


class Doubt(Exception):
    """A rule or a hook that could not be read or asked."""


# --- where the rules are ------------------------------------------------------------------------------------------
def _managed():
    return Path("/etc/claude-code")


def _cwd():
    try:
        return os.getcwd()
    except OSError:                          # the folder is gone
        return None


def projects(meta):
    """The folders the session was started in: the job's, what Claude Code says, its process's (Linux)."""
    out = [(meta or {}).get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR")]
    pid = os.environ.get("CLAUDE_PID", "")
    if pid.isdigit():
        try:
            out.append(os.readlink("/proc/%s/cwd" % pid))
        except OSError:
            pass
    return [Path(p) for p in dict.fromkeys(os.path.realpath(p) for p in out if isinstance(p, str) and p)]


def _main_checkout(root):
    """The main checkout of a git worktree: its settings.local.json counts in the worktree too."""
    try:
        text = (root / ".git").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    parts = (root / text.partition("gitdir:")[2].strip()).resolve().parts
    return Path(*parts[:-3]) if len(parts) > 3 and parts[-3:-1] == (".git", "worktrees") else None


def _load(path):
    """The settings in `path`; {} when there is no such file; Doubt when it cannot be read."""
    try:
        if not path.exists():
            return {}
        if not path.is_file() or path.stat().st_size > MOST:
            raise Doubt("%s is no settings file" % path)
        d = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise Doubt("%s cannot be read (%s)" % (path, type(e).__name__)) from None
    if not isinstance(d, dict):
        raise Doubt("%s holds no settings" % path)
    return d


def settings(meta, cwd):
    """-> [(settings, folder its `/path` rules start at, its hooks count for this session)]"""
    m = _managed()
    paths = [(p, m, True) for p in [m / "managed-settings.json", *sorted((m / "managed-settings.d").glob("*.json"))]]
    user = accounts.session_dir()           # we run inside the session this is about
    paths.append((user / "settings.json", user, True))
    own = projects(meta)
    own += [x for x in map(_main_checkout, own) if x]
    wide = [q for p in own + ([Path(cwd)] if cwd else []) for q in (p, *p.parents)]
    wide += [x for x in map(_main_checkout, dict.fromkeys(wide)) if x]
    for root in dict.fromkeys(own + wide):
        paths += [(root / ".claude" / n, root, root in own) for n in ("settings.json", "settings.local.json")]
    seen, out = set(), []
    for path, root, live in paths:
        real = os.path.realpath(path)
        if real not in seen:
            seen.add(real)
            d = _load(path)
            if d:
                out.append((d, root, live))
    return out


# --- a command and a rule -----------------------------------------------------------------------------------------
def _subst(text):
    """Cut each `$(...)` / backtick substitution out of `text` (a placeholder word stays, so `gui/$(id -u)` is one
    word) -> (text, [inner texts]); single quotes hold no substitution."""
    out, inner, i, q = [], [], 0, None
    while i < len(text):
        c = text[i]
        if q == "'":
            q = None if c == "'" else q
        elif c == "'" and q is None:
            q = "'"
        elif c == '"':
            q = None if q == '"' else '"'
        elif c == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        elif c == "`" or text.startswith("$(", i):
            j, depth = (i + 1, 0) if c == "`" else (i + 2, 1)
            while j < len(text) and (text[j] != "`" if c == "`" else depth):
                depth += {"(": 1, ")": -1}.get(text[j], 0) if c != "`" else 0
                j += 1
            inner.append(text[i + (1 if c == "`" else 2):j - (0 if c == "`" or depth else 1)])
            out.append("_ccbsub_")
            i = j + (1 if c == "`" else 0)
            continue
        out.append(c)
        i += 1
    return "".join(out), inner


def _commands(text):
    """`text` -> [[tokens] of each simple command]; [] when it does not lex (an open quote). Redirections (an fd
    number, `>` / `2>&1` / `<<EOF` ..., and their target) are dropped."""
    lex = shlex.shlex(text.replace("\\\n", " "), posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        toks = list(lex)
    except ValueError:
        return []
    out, cur, skip = [], [], False
    for t in toks:
        if t and all(c in "<>&|" for c in t) and ("<" in t or ">" in t):
            if cur and cur[-1].isdigit():
                cur.pop()
            skip = True
        elif t and all(c in "();|&\n" for c in t):
            out, cur, skip = out + [cur] if cur else out, [], False
        elif skip:
            skip = False
        else:
            cur.append(t)
    return out + [cur] if cur else out


def simple(cmd):
    """The argv and every simple command in it: what `sh -c TEXT` runs, too."""
    out, todo = [], [(list(cmd), 0)]
    while todo:
        words, depth = todo.pop()
        out.append(words)
        for i, w in enumerate(words[:-1]):
            if depth < 5 and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", w) and any(os.path.basename(x) in SHELLS for x in words[:i]):
                text, inner = _subst(words[i + 1])
                todo += [(c, depth + 1) for t in [text] + inner for c in _commands(t)]
                break
    return out


def texts(cmd):
    """The texts a rule may be written for: CMD and each simple command, quoted and not, with and without wrappers."""
    out = []
    for words in simple(cmd):
        i = 0
        while i < len(words):
            out += [shlex.join(words[i:]), " ".join(words[i:])]
            if os.path.basename(words[i]) in WRAPPERS:           # its options may take values: every start is tried
                out += [t for j in range(i + 1, min(len(words), i + 20)) for t in (shlex.join(words[j:]), " ".join(words[j:]))]
                break
            if not ASSIGN.match(words[i]):
                break
            i += 1
    return list(dict.fromkeys(out))


def _spec(rule):
    """`Tool(spec)` -> (tool, spec or None)."""
    tool, bracket, spec = rule.strip().partition("(")
    return tool.strip(), re.sub(r"\\([()\\])", r"\1", spec[:-1] if spec.endswith(")") else spec) if bracket else None


def matches(spec, forms):
    """A Bash rule's text (None: every command) fits one of `forms`."""
    if spec is None:
        return True
    if spec.endswith(":*"):
        spec = spec[:-2] + " *"
    bare = spec.endswith(" *")               # `make *` fits `make` too
    pat = ".*".join(map(re.escape, (spec[:-2] if bare else spec).split("*"))) + (r"(?:\s.*)?" if bare else "")
    return any(re.fullmatch(pat, f, re.DOTALL) for f in forms)


def _path_rule(spec, root):
    """A Read / Edit rule's path as a pattern for absolute paths (gitignore's way, as Claude Code reads it)."""
    if spec.startswith("//"):
        base, spec = "", spec[1:]
    elif spec.startswith("~/"):
        base, spec = os.path.expanduser("~"), spec[1:]
    elif spec.startswith("/"):
        base = str(root)
    else:
        spec, base = spec[2:] if spec.startswith("./") else spec, None
    spec = spec[:-3] if spec.endswith("/**") else spec
    out, i = "", 0
    while i < len(spec):
        if spec.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif spec.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            out, i = out + {"*": "[^/]*", "?": "[^/]"}.get(spec[i], re.escape(spec[i])), i + 1
    return re.compile(("(?:.*/)" if base is None else re.escape(base)) + out + "(?:/.*)?", re.DOTALL)


def _paths(words, cwd):
    out = []
    for w in words:
        for p in dict.fromkeys((w, w.partition("=")[2])):
            if p and len(p) < 4096 and "\0" not in p:
                p = os.path.join(cwd or "/", os.path.expanduser(p))
                out += [os.path.normpath(p), os.path.realpath(p)]
    return list(dict.fromkeys(out))


def _rules(d, key):
    rules = (d.get("permissions") or {}).get(key) or []
    if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
        raise Doubt("the permission rules cannot be read")
    return rules


def by_rule(forms, paths, loaded, own_rules=(), command=True):
    """The first rule that refuses -> text, or None."""
    allowed = []
    for d, root, _live in loaded + [({"permissions": {"deny": [str(r) for r in own_rules]}}, Path("/"), False)]:
        for rule in _rules(d, "deny") + _rules(d, "ask"):
            tool, spec = _spec(rule)
            if tool == "Bash" and command and matches(spec, forms):
                return "the rule %s" % rule
            if tool in ("Read", "Edit", "Write") and spec and any(_path_rule(spec, root).fullmatch(p) for p in paths):
                return "the rule %s" % rule
        if command:
            allowed += [s for t, s in map(_spec, _rules(d, "allow")) if t == "Bash"]
            out = (d.get("sandbox") or {}).get("excludedCommands") or []
            for spec in out if isinstance(out, list) else ():
                one = [str(spec), str(spec) + " *"]
                if any(matches(s, [PREFIX + f for f in forms[:2]]) for s in one) and not any(matches(s, forms) for s in one):
                    return "sandbox.excludedCommands names ccbridge, not this command"
    if any(matches(s, [PREFIX + f for f in forms[:2]]) for s in allowed) and not any(matches(s, forms) for s in allowed):
        return "a rule allows ccbridge, not this command"
    return None


# --- the hooks ----------------------------------------------------------------------------------------------------
def _hooks(loaded):
    if any(d.get("disableAllHooks") is True for d, _r, live in loaded if live):
        return []
    out = []
    for d, _root, live in loaded:
        groups = (d.get("hooks") or {}).get("PreToolUse") if live else None
        for g in groups or []:
            m = g.get("matcher") or ""
            try:
                fits = m in ("", "*") or re.fullmatch(m, "Bash")
            except re.error:
                fits = True
            out += [h for h in g.get("hooks") or [] if fits and h.get("type") == "command" and h.get("command") and not h.get("async")]
    seen = []
    return [h for h in out if not (h in seen or seen.append(h))]


def _ask(argv, data, cwd, env, limit):
    """One hook's answer -> (exit code, stdout, stderr). In a session of its own: at its limit all its processes go."""
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, start_new_session=True)
    except OSError as e:
        raise Doubt("a hook could not be started (%s)" % type(e).__name__) from None
    try:
        out, err = p.communicate(data, timeout=limit)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        raise Doubt("a hook did not answer in %s s" % limit) from None
    finally:
        if p.poll() is None:                 # its limit, or a signal to this process
            proctree.kill_tree(p)
            p.wait()
            for f in (p.stdin, p.stdout, p.stderr):
                f.close()


def by_hook(cmd, loaded, project):
    """What a hook says against CMD -> text, or None."""
    cwd = _cwd()
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": shlex.join(cmd), "description": "behind ccbridge read"},
             "cwd": cwd or "/", "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID", ""), "transcript_path": ""}
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(project or cwd or "/"))
    for h in _hooks(loaded):
        more = h.get("args")
        argv = [h["command"], *map(str, more)] if isinstance(more, list) else ["sh", "-c", h["command"]]
        limit = h.get("timeout")
        code, out, err = _ask(argv, json.dumps(event).encode(), cwd, env, min(limit, HOOK_S) if type(limit) in (int, float) and limit > 0 else HOOK_S)
        if code == 2:
            return "a hook: " + _line(err.decode("utf-8", "replace"))
        try:
            said = json.loads(out.decode("utf-8", "replace")) if code == 0 and out.strip() else {}
        except ValueError:
            continue                         # plain text: no decision
        own = said.get("hookSpecificOutput") if isinstance(said, dict) else None
        own = own if isinstance(own, dict) else {}
        if own.get("permissionDecision") in ("deny", "ask"):
            return "a hook: " + _line(own.get("permissionDecisionReason"))
        if isinstance(said, dict) and (said.get("decision") == "block" or said.get("continue") is False):
            return "a hook: " + _line(said.get("reason") or said.get("stopReason"))
    return None


def _line(s):
    return " ".join(str(s or "no reason given").split())[:400]


def refusal(cmd=None, file=None, meta=None):
    """Why this command (or the reading of this file) is refused, or None."""
    try:
        cwd = _cwd()
        loaded = settings(meta, cwd)
        own = (meta or {}).get("disallowed_tools") or []
        if cmd is None:
            return by_rule([], _paths([file], cwd), loaded, own, command=False)
        forms = texts(cmd)
        paths = _paths(dict.fromkeys(w for c in simple(cmd) for w in c), cwd)
        return by_rule(forms, paths, loaded, own) or by_hook(cmd, loaded, next(iter(projects(meta)), None))
    except Doubt as e:
        return "cannot tell whether it is allowed: %s" % e
    except (AttributeError, TypeError, ValueError, RecursionError) as e:      # settings of an unknown shape
        return "cannot tell whether it is allowed: %s" % type(e).__name__
