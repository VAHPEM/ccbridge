# -*- coding: utf-8 -*-
"""Stream "mast" of the board's Log tab: where the Mast audit logs are and how one event is shown.

Sources (format: `~/mast/docs/ENVELOPE.md`, "Audit log": JSONL, one file per session): every `--mast` task's run
(`task.json` `mast` + `beacon_run`) -> `<run>/mast/audit/<session>.jsonl` (`mast.audit_dir`), grouped by the task's
repo key (`logs.repo_key`); a standalone `~/.mast/audit/*.jsonl` -> key "standalone". A file id is
`<task id>/<file name>` (or `standalone/<file name>`); only regular files with a plain name, never through a symlink,
and at most `LIST_MAX` directory entries are looked at per request. Read-only: nothing here writes.

`kept`: what the Log tab derives from every task.json (one read per task: most of an index request's time) is kept while
the tasks folder and the Terminal's repos / sessions / renames files keep their (mtime, size, inode), at most `TTL`
seconds (a task.json rewritten in place changes no folder). The audit folders themselves are listed on every request."""
import json
import os
import re
import stat
import threading
import time
from pathlib import Path

from . import config, logs, mast, tasks, termalias, webruns

STANDALONE = "standalone"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.jsonl")
TASK_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
LIST_MAX = 2000           # directory entries looked at per request, all audit folders together
FIELD_MAX = 300
CONTENT_MAX = 8000        # a raw content field sent to the page (it shows 300 chars behind "expand")
KNOWN = ("v", "ts", "session", "event", "call", "upstream", "tool", "args_sha256", "channel", "chars", "shown",
         "truncated", "findings", "semantic", "mode", "gate", "status", "elapsed_ms", "handle", "of_call", "note",
         "content", "redacted", "tripwire", "pin")
SECONDARY = ("call", "channel", "mode", "status", "elapsed_ms", "args_sha256", "handle", "of_call", "redacted", "note",
             "tripwire", "pin", "semantic")
ERRORS = ("error", "timeout", "unavailable", "oversize")
TTL = 10.0                # seconds a value derived from the task.json files is kept at most
_kept, _kept_lock = {}, threading.Lock()                  # name -> (inputs' signature, made at (monotonic), value)


def _sig(p):
    try:
        st = os.stat(p)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def kept(name, build):
    """`build()` (its value is never changed by a caller), made again when a task came or went (the tasks folder's
    mtime), when the Terminal's repos.json, sessions.json or renames.json changed, or after TTL seconds."""
    term = config.home() / "term"
    sig = (str(config.home()), _sig(config.tasks_dir()),
           *(_sig(term / n) for n in ("repos.json", "sessions.json", "renames.json")))
    now = time.monotonic()
    hit = _kept.get(name)
    if hit is not None and hit[0] == sig and 0 <= now - hit[1] < TTL:
        return hit[2]
    value = build()                                       # signature taken first: a change during the build shows next time
    with _kept_lock:
        _kept[name] = (sig, now, value)
    return value


def mast_tasks():
    """-> ((task id, audit folder, real repo path now), ...) of every `--mast` task (`kept`)."""
    def build():
        out, renames = [], termalias.renames()
        for t in tasks.all_tasks():
            d = t.data
            run, repo = d.get("beacon_run"), d.get("repo")
            if not d.get("mast") or not isinstance(run, str) or not isinstance(repo, str) or not TASK_RE.fullmatch(t.id):
                continue
            out.append((t.id, mast.audit_dir(run), os.path.realpath(webruns.repo_now(d, renames)["repo"])))
        return tuple(out)
    return kept("mast_tasks", build)


def standalone_dir():
    """`~/.mast/audit`, or `CCBRIDGE_MAST_AUDIT` (the tests set it: they never read the real one)."""
    given = os.environ.get("CCBRIDGE_MAST_AUDIT")
    return Path(given) if given else Path(os.path.expanduser("~")) / ".mast" / "audit"


def _files(d, prefix, seen):
    """-> [(file id, path, mtime)] of the audit folder `d` (not followed when it is a symlink)."""
    out = []
    try:
        if not stat.S_ISDIR(os.lstat(d).st_mode):
            return out
        it = os.scandir(d)
    except OSError:
        return out
    with it:
        for e in it:
            seen[0] += 1
            if seen[0] > LIST_MAX:
                break
            if not NAME_RE.fullmatch(e.name):
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                out.append((prefix + e.name, e.path, st.st_mtime))
    return out


def sources():
    """-> {repo key: {"name", "repo", "files": [(file id, path, mtime)] newest first}} of every Mast audit source."""
    seen, out = [0], {}
    for tid, audit, real in mast_tasks():                                   # real: where a renamed repo is now
        src = out.setdefault(logs.repo_key(real), {"name": os.path.basename(real), "repo": real, "files": []})
        src["files"] += _files(audit, tid + "/", seen)
    alone = _files(standalone_dir(), STANDALONE + "/", seen)
    if alone:
        out[STANDALONE] = {"name": "(standalone)", "repo": "", "files": alone}
    for src in out.values():
        src["files"].sort(key=lambda f: (f[2], f[0]), reverse=True)
    return out


def text(v, cap=FIELD_MAX):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= cap else s[:cap] + f" …(cut, {len(s) - cap} more chars)"


def level(rec):
    """Mast events have no level; the tab's filter uses: error (a failed call, a tripwire), warn (findings, a gate
    that did not plainly allow, a budget event), info (the rest)."""
    gate = rec.get("gate") if isinstance(rec.get("gate"), dict) else {}
    if rec.get("status") in ERRORS or rec.get("event") == "tripwire":
        return "error"
    if rec.get("findings") or rec.get("event") in ("budget", "pins") or gate.get("action") not in (None, "allow"):
        return "warn"
    return "info"


def parsed(raw, fields):
    """`fields(record)` of one JSON line; a line that is no object, or that fails to parse or to be shown (nested so
    deep that json raises RecursionError, which is no ValueError), is one "bad" row: it never fails its page."""
    try:
        rec = json.loads(raw.decode("utf-8", "replace"))
        if isinstance(rec, dict):
            return fields(rec)
    except (ValueError, TypeError, RecursionError):
        pass
    return {"bad": True, "text": text(raw.decode("utf-8", "replace"))}


def row(raw):
    """One audit line -> the fields the tab shows (all strings, each cut); unknown keys as [key, value] pairs."""
    return parsed(raw, _row)


def _row(rec):
    where = " / ".join(text(rec[k], 120) for k in ("upstream", "tool") if rec.get(k) not in (None, ""))
    gate = rec.get("gate")
    decision = ""
    if isinstance(gate, dict):
        decision = text(gate.get("action", ""), 60) + (f": {text(gate.get('reason'), 200)}" if gate.get("reason") else "")
    elif gate is not None:
        decision = text(gate)
    sizes = ", ".join(f"{k}={text(rec[k], 80)}" for k in ("chars", "shown", "truncated") if k in rec)
    finds = rec.get("findings")
    if isinstance(finds, list):
        finds = ", ".join(text(f.get("rule_id", "?"), 40) + (f" ({text(f.get('severity'), 20)})" if f.get("severity")
                                                              else "") if isinstance(f, dict) else text(f, 40)
                          for f in finds[:50])
    out = {"at": text(rec.get("ts", ""), 64), "event": text(rec.get("event", ""), 40), "where": where,
           "decision": decision, "sizes": sizes, "findings": text(finds or "", FIELD_MAX),
           "session": text(rec.get("session", ""), 80), "level": level(rec),
           "fields": [[k, text(rec[k])] for k in SECONDARY if k in rec],
           "extra": [[text(k, 60), text(v)] for k, v in rec.items() if k not in KNOWN][:40]}
    if "content" in rec:
        c = rec["content"] if isinstance(rec["content"], str) else text(rec["content"], CONTENT_MAX)
        out["content"] = text(c, CONTENT_MAX)
    return out


def match_text(r):
    """What the "source / by" filter looks at for a Mast row."""
    return " ".join((r.get("event", ""), r.get("where", ""), r.get("session", ""))).lower()
