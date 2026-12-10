# -*- coding: utf-8 -*-
"""Stream "orch" ("Orchestrators") of the Log tab: every message between orchestrators, read-only. The store is
written by `ccbridge orch msg` (another module); this one only reads it: `<ccbridge home>/orch/messages.jsonl` and
its rotated `messages-<yyyymmdd>[-N].jsonl`, one JSON object per line (`{"v": 1, "id", "ts", "from", "to": [...], "re",
"urgent", "kind": "msg"|"system", "text"}`; unknown keys ignored). A line that is no such object, or whose `v` is
not 1, is skipped and counted (`skipped`), never shown.

Keys: `all` (every message), `app` (messages from or to an `app:<name>`), and per repo a 12-hex key of its name
(the repo part of `<repo>/p<N>` / `<repo>/eureka`, or a `repo:<name>` recipient). Pages reuse logread's bounded
reader (`logread.page`: READ_MAX bytes, FILES_MAX files, file ids from the listing only). A missing folder or file
is an empty stream. Filters: `level=urgent` (only urgent), `by` (sender, substring), `q` (sender, recipients, text).
A reply carries its parent's first words (`re_text`) when the parent lies in what the page read or PARENT_MAX
bytes older."""
import datetime
import hashlib
import json
import os
import re
import threading

from . import config, logread

NAME = "Orchestrators"
CURRENT = "messages.jsonl"
ROTATED_RE = re.compile(r"messages-(\d{8})(?:-(\d{1,4}))?\.jsonl")   # a day's 2nd, 3rd... rotation: `-1`, `-2`, ...
ALL, APP = "all", "app"
KEY_RE = re.compile(r"all|app|[0-9a-f]{12}")
LIST_MAX = 2000           # entries of the folder looked at
TEXT_MAX = 1000           # the store's own limit; a longer text is cut with its mark
FIELD_MAX = 200           # an id / identity
TO_MAX = 64               # recipients kept per message
FIRST_WORDS = 60          # characters of a parent's text shown on its reply
INDEX_MAX = 2 * 1024 * 1024        # bytes read per index answer (counts and repos), newest first
PARENT_MAX = 256 * 1024            # bytes read past a page's end looking for its replies' parents
REPO_RE = re.compile(r"[^\x00-\x1f\x7f/]{1,128}")
_index_lock = threading.Lock()
_index = {}               # "v" -> (signature, today, answer)


def orch_dir():
    """The message store's folder: `<ccbridge home>/orch` (a reader-side default; no config key yet)."""
    return config.home() / "orch"


def files():
    """-> [(file id, path)], newest first: `messages.jsonl` (id `messages@<inode>`: a cursor into it still finds it
    once the store renames it, `resolve`), then the rotated files by (date, rotation number), newest first."""
    d = orch_dir()
    rotated, current = [], None
    try:
        with os.scandir(d) as it:
            for n, e in enumerate(it):
                if n >= LIST_MAX:
                    break
                m = ROTATED_RE.fullmatch(e.name)
                if e.name == CURRENT:
                    current = (f"{e.name[:-6]}@{e.inode()}", e.path)
                elif m:
                    rotated.append(((m.group(1), int(m.group(2) or 0)), (e.name[:-6], e.path)))
    except OSError:
        return []
    return ([current] if current else []) + [f for _k, f in sorted(rotated, reverse=True)]


def resolve(fl, cursor):
    """A cursor into a `messages@<inode>` no longer listed (the store rotated it) -> the same cursor into the listed
    file with that inode; else unchanged (an unknown file id stays a bad cursor, never another file)."""
    fid, sep, rest = (cursor or "").partition("|")
    if not sep or not fid.startswith("messages@") or any(f == fid for f, _p in fl):
        return cursor
    for f, p in fl:
        try:
            if str(os.lstat(p).st_ino) == fid[9:]:
                return f"{f}|{rest}"
        except OSError:
            pass
    return cursor


def repo_of(ident):
    """An identity or recipient -> its repo name, or None (`app:`, `ccbridge`, `all`, unknown)."""
    if ident.startswith("app:"):
        return None
    if ident.startswith("repo:"):
        name = ident[5:]
    elif "/" in ident:
        name = ident.rsplit("/", 1)[0]
    else:
        return None
    return name if REPO_RE.fullmatch(name) else None


def key_of(name):
    """A repo name -> its 12-hex key (never `all` / `app`, so a repo named "app" is no clash)."""
    return hashlib.sha256(("orch-repo:" + name).encode("utf-8")).hexdigest()[:12]


def _str(v, cap=FIELD_MAX):
    return isinstance(v, str) and 0 < len(v) <= cap


def row(raw):
    """One store line -> the shown fields plus `_keys` (the index keys it belongs to), or {"skip": True}."""
    try:
        rec = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return {"skip": True}
    if not isinstance(rec, dict) or rec.get("v") != 1 or type(rec.get("v")) is not int:
        return {"skip": True}
    to, re_, kind, text = rec.get("to"), rec.get("re"), rec.get("kind", "msg"), rec.get("text")
    if not (_str(rec.get("id")) and _str(rec.get("ts"), 64) and _str(rec.get("from")) and isinstance(to, list)
            and all(_str(x) for x in to) and (re_ is None or _str(re_)) and kind in ("msg", "system")
            and isinstance(text, str) and isinstance(rec.get("urgent", False), bool)):
        return {"skip": True}
    names = {repo_of(x) for x in [rec["from"]] + to} - {None}
    keys = {key_of(n) for n in names} | ({APP} if any(x.startswith("app:") for x in [rec["from"]] + to) else set())
    return {"id": rec["id"], "at": rec["ts"], "from": rec["from"], "to": to[:TO_MAX], "more_to": max(0, len(to) - TO_MAX),
            "re": re_, "urgent": rec.get("urgent", False), "kind": kind, "text": logread.text(text, TEXT_MAX),
            "_keys": keys, "_names": names}


def _day(ts):
    try:
        t = datetime.datetime.fromisoformat(ts[:-1] + "+00:00" if ts.endswith("Z") else ts)
    except ValueError:
        return None
    return t.astimezone().date() if t.tzinfo else t.date()


def index_entry():
    """-> {"id": "orch", "name", "repos": [{"key", "name", "today", "more"}]}: `all` first, then `app`, then the
    repos by name; reads at most INDEX_MAX bytes, newest first (a repo seen only further back is not listed; a count
    that did not fit says "more"). Kept while no store file changed and the day is the same."""
    fl = files()
    sig = []
    for _fid, p in fl:
        try:
            st = os.stat(p)
            sig.append((p, st.st_size, st.st_mtime_ns, st.st_ino))
        except OSError:
            pass
    today = datetime.date.today()
    with _index_lock:
        hit = _index.get("v")
        if hit and hit[0] == sig and hit[1] == today:
            return hit[2]
    counts, names, apps, more, budget = {ALL: 0}, {}, False, False, INDEX_MAX
    for _fid, p in fl:
        items, used, rest = logread.read_back(p, None, budget)
        budget -= used
        last_today = True
        for _r, raw in items:
            r = row(raw) if raw is not None else {"skip": True}
            if r.get("skip"):
                continue
            last_today = _day(r["at"]) == today
            for n in r["_names"]:
                names.setdefault(key_of(n), n)
            apps = apps or APP in r["_keys"]
            if last_today:
                counts[ALL] += 1
                for k in r["_keys"]:
                    counts[k] = counts.get(k, 0) + 1
        if rest is not None:
            more = last_today
            break
    repos = [{"key": ALL, "name": "all messages", "today": counts[ALL], "more": more}]
    if apps:
        repos.append({"key": APP, "name": "apps", "today": counts.get(APP, 0), "more": more})
    for k, n in sorted(names.items(), key=lambda x: (x[1].lower(), x[0])):
        repos.append({"key": k, "name": n, "today": counts.get(k, 0), "more": more})
    out = {"id": "orch", "name": NAME, "repos": repos}
    with _index_lock:
        _index["v"] = (sig, today, out)
    return out


def query(key, cursor=None, level="", by="", q="", number=1):
    """One page of messages of `key`, newest first: logread.page's {"lines", "older", "read"} plus "skipped" (lines
    skipped: malformed or another `v`), "stream", "key", "name". BadRequest for an unknown key, level or cursor."""
    level, by, q = (level or "").lower(), (by or "").lower(), (q or "").lower()
    if level not in ("", "urgent"):
        raise logread.BadRequest("bad level")
    if not KEY_RE.fullmatch(key or ""):
        raise logread.BadRequest("unknown repo")
    name = {ALL: "all messages", APP: "apps"}.get(key)
    fl = files()
    cursor = resolve(fl, cursor)
    seen, skipped = {}, [0]

    def parse(raw):
        r = row(raw)
        if not r.get("skip"):
            seen.setdefault(r["id"], r)
            if name is None and key in r["_keys"]:
                name_box[0] = next(n for n in r["_names"] if key_of(n) == key)
        return r
    name_box = [name]
    keep = None if key == ALL else (lambda r: r is not None and (bool(r.get("skip")) or key in r["_keys"]))

    def match(r, _raw):
        if r.get("skip"):
            skipped[0] += 1
            return False
        if level and not r["urgent"]:
            return False
        if by and by not in r["from"].lower():
            return False
        return not q or q in f"{r['from']} {' '.join(r['to'])} {r['text']}".lower()
    out = logread.page([(f, p, keep) for f, p in fl], cursor, parse, match, show_markers=not (level or by or q),
                       number=number)
    if key not in (ALL, APP) and name_box[0] is None:
        name_box[0] = _find_name(key)
        if name_box[0] is None:
            raise logread.BadRequest("unknown repo")
    want = {r["re"] for r in out["lines"] if r.get("re") and r["re"] not in seen}
    if want and out["older"]:
        _more_parents(fl, out["older"], want, seen)
    for r in out["lines"]:
        r.pop("_keys", None), r.pop("_names", None)
        parent = seen.get(r.get("re")) if r.get("re") else None
        if parent is not None:
            r["re_from"], r["re_text"] = parent["from"], first_words(parent["text"])
    out.update(stream="orch", key=key, name=name_box[0], skipped=skipped[0])
    return out


def first_words(text):
    s = " ".join(text.split())
    return s if len(s) <= FIRST_WORDS else s[:FIRST_WORDS].rsplit(" ", 1)[0] + "…"


def _more_parents(fl, cursor, want, seen):
    """Read up to PARENT_MAX bytes older than `cursor` for the ids in `want` (into `seen`)."""
    def parse(raw):
        r = row(raw)
        if not r.get("skip") and r["id"] in want:
            seen.setdefault(r["id"], r)
        return r
    logread.page([(f, p, None) for f, p in fl], cursor, parse, lambda r, raw: False, show_markers=False,
                 budget=PARENT_MAX)


def _find_name(key):
    """A repo key not on the page read: its name from the index (its newest INDEX_MAX bytes), else None."""
    for r in index_entry()["repos"]:
        if r["key"] == key:
            return r["name"]
    return None
