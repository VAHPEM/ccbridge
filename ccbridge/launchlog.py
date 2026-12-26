# -*- coding: utf-8 -*-
"""The launch log (plan stopall-1211 T3, REQ-46 arm "tag_launchlog"): which launchd jobs a pane or a worker started.

A Bash hook in every Claude Code pane (`termlaunch.hooks()`) and every worker job (`worker_sandbox`) runs `python3
-I -S launchlog.py RECORD WHO [PANE_DIR]` with the hook's JSON on stdin. At PreToolUse it parses each `launchctl submit
-l <label>`, `launchctl bootstrap <domain> <plist>` and `launchctl load <plist>` the command holds (also inside `sh -c
'...'`, `&&` / `;` / `|` chains, `$(...)` / backticks, after `env` / `sudo` / `nohup`; redirections dropped) and keeps
them, with the labels `launchctl list` shows loaded then, in a pending file (RECORD.pending/, by tool_use_id). At
PostToolUse / PostToolUseFailure it records only the labels loaded now and not before (F1: a launchctl that never ran,
was denied or failed `already loaded` records nothing), one JSON line per job: {"at", "how", "label", "plist", "who"
("pane" | "job"), "pane", "session", "cwd"}, appended to RECORD (`~/.ccbridge/launchlog.jsonl`, mode 0600) with
O_APPEND under its flock, one write per line. The hook never blocks or changes the command: it prints nothing and
exits 0 whatever happens (a broken record never stops the tool call); a command without "launchctl" costs one read of
stdin. Known miss: a Bash call run in the background ends its Post hook before launchctl ran: not recorded.

Stop all (`stopall_bg.find`) stops a launchd job only when its label (or its plist) is in this record and still
loaded; a job that only lies under a ccbridge path is listed as "not by record" (`save_notrec` / `notrec`), never
touched. Known miss: a submit made inside a script (a python subprocess) passes no Bash hook: it is not recorded.
Entries whose label is no longer loaded and older than KEEP_S are pruned (`prune`). Standard library only: this file
is also run as a plain script (`-I`: no ccbridge module is importable there)."""
import os
import sys
import time

NAME, NOTREC, PENDING = "launchlog.jsonl", "stopall-notrec.json", ".pending"
POST = ("PostToolUse", "PostToolUseFailure")
KEEP_S = 7 * 86400
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
PREFIX = {"sudo", "env", "exec", "command", "nohup", "time", "nice", "builtin"}
WHY = "found, not started by ccbridge by record: not stopped"
WHY_PLIST = "loaded by a pane from a plist outside ccbridge paths (maybe Ve's own): not stopped"


def _base(t):
    return t.rsplit("/", 1)[-1]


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
    number, `>` / `2>&1` / `<<EOF` ..., and their target) are dropped: they name no plist."""
    import shlex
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


def _plist_label(p):
    try:
        import plistlib
        with open(p, "rb") as fh:
            v = plistlib.load(fh).get("Label")
        return v if isinstance(v, str) and v else None
    except Exception:  # noqa: BLE001 - not there yet, not a plist: no label now
        return None


def _paths(args, cwd):
    out = []
    for a in args:
        p = os.path.expanduser(a)
        p = os.path.normpath(p if os.path.isabs(p) else os.path.join(cwd or "/", p))
        if not os.path.isdir(p):
            out.append({"label": _plist_label(p), "plist": p})
    return out


def _launchctl(rest, cwd):
    if not rest:
        return []
    sub, rest = rest[0], rest[1:]
    if sub == "submit":
        k = 0
        while k < len(rest) and rest[k] != "--":
            if rest[k] == "-l" and k + 1 < len(rest):
                return [{"how": "submit", "label": rest[k + 1], "plist": None}]
            k += 2 if rest[k] in ("-p", "-o", "-e") else 1
        return []
    if sub == "bootstrap" and len(rest) > 1:
        return [dict(x, how="bootstrap") for x in _paths(rest[1:], cwd)]
    if sub == "load":
        args, k = [], 0
        while k < len(rest):
            if rest[k] in ("-S", "-D"):
                k += 2
                continue
            if not rest[k].startswith("-"):
                args.append(rest[k])
            k += 1
        return [dict(x, how="load") for x in _paths(args, cwd)]
    return []


def parse(command, cwd=None, depth=0):
    """-> [{"how", "label", "plist"}] for each launchctl submit / bootstrap / load in the shell `command`."""
    import re
    out = []
    text, inner = _subst(command or "") if depth < 5 else ("", [])
    for toks in _commands(text):
        i = 0
        while i < len(toks):
            t = toks[i]
            if re.match(r"^[A-Za-z_]\w*=", t):
                i += 1
            elif _base(t) in PREFIX:
                i += 1
                while i < len(toks) and toks[i].startswith("-"):
                    i += 1
            elif t.endswith("ccbridge") and toks[i + 1:i + 3] == ["read", "--"]:      # `ccbridge read -- CMD` runs CMD
                i += 3
            else:
                break
        if i >= len(toks):
            continue
        cmd = _base(toks[i])
        if cmd == "cd" and i + 1 < len(toks):       # `cd DIR && launchctl load x.plist`: x.plist is in DIR
            cwd = os.path.join(cwd or "/", os.path.expanduser(toks[i + 1]))
        elif cmd == "launchctl":
            out += _launchctl(toks[i + 1:], cwd)
        elif cmd in SHELLS:
            for j in range(i + 1, len(toks) - 1):
                o = toks[j]
                if not o.startswith("-") or o.startswith("--"):
                    break
                if "c" in o[1:]:
                    out += parse(toks[j + 1], cwd, depth + 1)
                    break
    for t in inner:
        out += parse(t, cwd, depth + 1)
    return out


def append(record, rows):
    """Append `rows` (dicts) as JSON lines to `record`: O_APPEND, mode 0600, one write under its flock; a prune that
    replaced the file meanwhile is followed to the new one."""
    import fcntl
    import json
    if not rows:
        return
    data = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows).encode("utf-8")
    os.makedirs(os.path.dirname(record) or ".", mode=0o700, exist_ok=True)
    for _ in range(3):
        fd = os.open(record, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            st = os.fstat(fd)
            try:
                same = os.stat(record).st_ino == st.st_ino
            except OSError:
                same = False
            if same:
                os.fchmod(fd, 0o600)
                os.write(fd, data)
                return
        finally:
            os.close(fd)


def read(record):
    """-> [entries] of `record` (a broken line skipped); [] when it is missing."""
    import json
    out = []
    try:
        with open(record, encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                try:
                    e = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(e, dict) and (isinstance(e.get("label"), str) or isinstance(e.get("plist"), str)):
                    out.append(e)
    except OSError:
        pass
    return out


def recorded(entries):
    """-> (labels, plists) the record names; a plist's label read now when the hook could not (written later)."""
    labels, plists = set(), set()
    for e in entries:
        lab = e.get("label") if isinstance(e.get("label"), str) else None
        if isinstance(e.get("plist"), str):
            plists.add(os.path.realpath(e["plist"]))
            lab = lab or _plist_label(e["plist"])
        if lab:
            labels.add(lab)
    return labels, plists


def prune(record, loaded, now=None):
    """Drop entries whose label is not in `loaded` and that are older than KEEP_S (under the flock, atomic), and
    pending calls older than a day."""
    import fcntl
    import json
    now = time.time() if now is None else now
    pend = f"{record}{PENDING}"
    for n in (os.listdir(pend) if os.path.isdir(pend) else []):     # a call whose Post hook never came (denied)
        try:
            if now - os.lstat(os.path.join(pend, n)).st_mtime > 86400:
                os.unlink(os.path.join(pend, n))
        except OSError:
            pass
    try:
        fd = os.open(record, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        old = read(record)
        keep = [e for e in old if (recorded([e])[0] & set(loaded)) or not isinstance(e.get("at"), (int, float))
                or now - e["at"] < KEEP_S]
        if len(keep) == len(old):
            return
        tmp = f"{record}.tmp{os.getpid()}"
        wfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(wfd, "w", encoding="utf-8") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.writelines(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in keep)
        os.replace(tmp, record)
    finally:
        os.close(fd)


KEY, _last = "stopall.notrec", {}


def _kv():
    """`store_kv` with config `store` on, else None."""
    from . import tasks
    if not tasks.on():
        return None
    from . import store_kv
    return store_kv


def save_notrec(home, items, now=None):
    """The last look's launchd jobs found under a ccbridge path but not in the record (stopall-notrec.json, 0600). Config `store` on: the
    document `stopall.notrec`, the machine's, without what a job runs (`what` may name arguments, and every role reads the row); it
    is written only when the list changed, and a store that is away keeps no Stop all from its work."""
    import json
    if (kv := _kv()) is not None:
        items = [dict(x, what=f"launchd job {x.get('label')}") for x in items]
        _last["items"] = items
        try:
            kv.change(KEY, lambda d: d if isinstance(d, dict) and d.get("items") == items else {
                "at": time.time() if now is None else now, "items": items})
        except kv.store.orch_base.OrchestratorError:       # away, or a dry run where nothing may be written
            pass
        return
    from . import store_freeze
    path = os.path.join(str(home), NOTREC)
    tmp = f"{path}.tmp{os.getpid()}"
    with store_freeze.write(path):
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"at": time.time() if now is None else now, "items": items}, fh, ensure_ascii=False)
        os.replace(tmp, path)


def notrec(home):
    """-> [{"kind", "label", "what", "why"}] the last look listed as not by record; [] when none / unreadable."""
    import json
    if (kv := _kv()) is not None:
        try:
            d = kv.read(KEY)
        except kv.store.StoreError:
            d = _last                           # what this process saw
    else:
        try:
            with open(os.path.join(str(home), NOTREC), encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return []
    items = d.get("items") if isinstance(d, dict) else None
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _loaded_now():
    """-> the labels `launchctl list` shows now; None when it could not look (then nothing is recorded)."""
    import subprocess
    try:
        r = subprocess.run([os.environ.get("CCBRIDGE_LAUNCHLOG_LAUNCHCTL") or "/bin/launchctl", "list"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001 - could not look
        return None
    if r.returncode != 0:
        return None
    return {f[2] for f in (ln.split("\t") for ln in r.stdout.splitlines()[1:]) if len(f) == 3}


def _pending(record, d, cmd):
    """The pending file of this tool call: its tool_use_id (else session + command) hashed, beside the record."""
    import hashlib
    tid = d.get("tool_use_id")
    key = tid if isinstance(tid, str) and tid else f"{d.get('session_id')}\0{cmd}"
    return os.path.join(f"{record}{PENDING}", hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:40])


def _before(record, d, cmd, rows, extra):
    """PreToolUse: keep the call's candidate jobs and the labels loaded before it (0600, atomic); nothing recorded."""
    import json
    before = _loaded_now()
    if before is None:
        return
    path = _pending(record, d, cmd)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"at": time.time(), "rows": [dict(x, **extra) for x in rows], "before": sorted(before)}, fh)
    os.replace(tmp, path)


def _after(record, d, cmd):
    """PostToolUse / PostToolUseFailure: record only the candidate labels loaded now and NOT before the call: a
    launchctl that never ran, was denied (no Post hook at all) or failed (`already loaded`) records nothing."""
    import json
    path = _pending(record, d, cmd)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return
    with os.fdopen(fd, encoding="utf-8") as fh:
        p = json.load(fh)
    os.unlink(path)
    now = _loaded_now()
    if now is None or not isinstance(p, dict) or not isinstance(p.get("rows"), list):
        return
    before, rows, seen = set(p.get("before") or []), [], set()
    for x in p["rows"]:
        lab = x.get("label") if isinstance(x, dict) else None
        lab = lab if isinstance(lab, str) else _plist_label(x.get("plist")) if isinstance(x, dict) and \
            isinstance(x.get("plist"), str) else None
        if lab and lab in now and lab not in before and lab not in seen:
            seen.add(lab)
            rows.append(dict(x, label=lab, at=time.time()))
    append(record, rows)


def main(argv, stdin):
    """The hook: never raises, prints nothing, exit code 0. PreToolUse (or no event named) notes the candidates,
    PostToolUse / PostToolUseFailure records the jobs the call newly loaded."""
    try:
        raw = stdin.read()
        if b"launchctl" not in raw or len(argv) < 3:
            return 0
        import json
        d = json.loads(raw.decode("utf-8", "replace"))
        cmd = ((d.get("tool_input") or {}).get("command")) if isinstance(d, dict) else None
        if not isinstance(cmd, str):
            return 0
        if d.get("hook_event_name") in POST:
            _after(argv[1], d, cmd)
            return 0
        cwd = d.get("cwd") if isinstance(d.get("cwd"), str) else None
        rows = parse(cmd, cwd)
        if rows:
            _before(argv[1], d, cmd, rows, {"who": argv[2], "pane": argv[3] if len(argv) > 3 else None,
                                            "session": d.get("session_id"), "cwd": cwd})
    except BaseException:  # noqa: BLE001 - a broken record never stops the tool call
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv, sys.stdin.buffer))
