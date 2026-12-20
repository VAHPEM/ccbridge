# -*- coding: utf-8 -*-
"""Stream "orch" ("Orchestrators") of the Log tab: every message between orchestrators, read-only. The store is
written by `ccbridge orch msg` (another module); this one only reads it: `<ccbridge home>/orch/messages.jsonl` and
its rotated `messages-<yyyymmdd>[-N].jsonl`, one JSON object per line (`{"v": 1, "id", "ts", "from", "to": [...], "re",
"urgent", "kind": "msg"|"system", "text"}`; unknown keys ignored). A line that is no such object, or whose `v` is
not 1, is skipped and counted (`skipped`), never shown.

Keys: `all` (every message), `app` (messages from or to an `app:<name>`), and per repo a 12-hex key of its name
(the repo part of `<repo>/p<N>` / `<repo>/eureka`, or a `repo:<name>` recipient). Pages reuse logread's bounded
reader (`logread.read_back`, bounded bytes; files from the listing only, never a path from a request). A missing folder or file
is an empty stream. Optional fields (additive, `v` stays 1): `subject` (a string), `needs_reply` (identities) and
`from_plans` (the sender's plan ids at send time; malformed = absent).

The page lists conversations, not messages (`query`): a thread is a root message (`re` null, or a parent not read)
and every reply under it however deep; a row: last activity, participants, subject (`subject`, else the root's first
line cut to SUBJECT_MAX), count, heads-up (`system`) or message, and "waiting for" (the root's `needs_reply` minus
whoever replied in the thread); newest activity first, PAGE rows per page. `?thread=<root id>` sends one thread's
messages, oldest first. The threads come from the newest STORE_MAX bytes and are kept until a store file's size,
mtime or inode changes (`_store`): a poll of an unchanged store reads no message. Only conversations an orchestrator
wrote in are listed unless `notices`. Shown names are fixed labels (`logwho.stable_label`; the sender's plan when it
sent apart: `from_plan`, from the stored `from_plans`, else worked out by `logwho.plan_at`), raw task ids in texts
by short name (`logwho.short_ids`); `waiting` and the "who is doing what" table (`logwho.who_table`) use the same
fixed labels (`logwho.stable_label`), never today's plan."""
import datetime
import hashlib
import json
import os
import re
import threading

from . import config, logread, logwho

NAME = "Orchestrators"
CURRENT = "messages.jsonl"
ROTATED_RE = re.compile(r"messages-(\d{8})(?:-(\d{1,4}))?\.jsonl")   # a day's 2nd, 3rd... rotation: `-1`, `-2`, ...
ALL, APP = "all", "app"
KEY_RE = re.compile(r"all|app|[0-9a-f]{12}")
LIST_MAX = 2000           # entries of the folder looked at
TEXT_MAX = 1000           # the store's own limit; a longer text is cut with its mark
FIELD_MAX = 200           # an id / identity
TO_MAX = 64               # recipients kept per message
SUBJECT_MAX = 120         # a thread's subject without its own `subject`: its root's first line, cut
PLANS_MAX = 20            # a message's `from_plans` (the sender's plans at send time): longer = absent
PLAN_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")
PEOPLE_MAX = 20           # participants listed per thread
THREAD_SHOW_MAX = 500     # messages of one thread sent (its newest)
DEPTH_MAX = 10000         # reply links followed up to a root
INDEX_MAX = 2 * 1024 * 1024        # bytes read per index answer (counts and repos), newest first
STORE_MAX = 4 * 1024 * 1024        # bytes read for the conversations, newest first (kept until a file changes)
REPO_RE = re.compile(r"[^\x00-\x1f\x7f/]{1,128}")
_index_lock = threading.Lock()
_index = {}               # "v" -> (signature, today, answer)
_threads = {}             # "v" -> (signature, (threads, skipped, more, rows)): `_store`; "a" -> anchored threads
ANCHOR_RE = re.compile(r"orch:[0-9a-f]{16}")      # page 1's "start": its newest message (`_anchor`)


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
    return hashlib.sha256(("orch-repo:" + name).encode("utf-8", "surrogateescape")).hexdigest()[:12]


def _str(v, cap=FIELD_MAX):
    return isinstance(v, str) and 0 < len(v) <= cap


def _ve(rec):
    """`Ve via Overview: ` for Ve's words relayed by the Overview pane and still proven (`overview_relay.marked`)."""
    if "ve_relay" not in rec:
        return ""
    try:
        from . import overview_relay
        return overview_relay.PREFIX if overview_relay.marked(rec) else ""
    except Exception:  # noqa: BLE001 - any doubt: plain information
        return ""


def _plan_ids(v):
    """A stored `from_plans`: a list of at most PLANS_MAX plausible task ids, else None (absent: `plan_at` decides)."""
    ok = isinstance(v, list) and len(v) <= PLANS_MAX and all(
        isinstance(x, str) and PLAN_ID_RE.fullmatch(x) for x in v)
    return list(v) if ok else None


def row(raw):
    """One store line -> the shown fields plus `_keys` (the index keys it belongs to), or {"skip": True}."""
    try:
        rec = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return {"skip": True}
    if not isinstance(rec, dict) or rec.get("v") != 1 or type(rec.get("v")) is not int:
        return {"skip": True}
    to, re_, kind, text = rec.get("to"), rec.get("re"), rec.get("kind", "msg"), rec.get("text")
    sub, need = rec.get("subject"), rec.get("needs_reply")
    if not (_str(rec.get("id")) and _str(rec.get("ts"), 64) and _str(rec.get("from")) and isinstance(to, list)
            and all(_str(x) for x in to) and (re_ is None or _str(re_)) and kind in ("msg", "system")
            and isinstance(text, str) and isinstance(rec.get("urgent", False), bool)):
        return {"skip": True}
    names = {repo_of(x) for x in [rec["from"]] + to} - {None}
    text = _ve(rec) + text
    keys = {key_of(n) for n in names} | ({APP} if any(x.startswith("app:") for x in [rec["from"]] + to) else set())
    return {"id": rec["id"], "at": rec["ts"], "from": rec["from"], "to": to[:TO_MAX], "more_to": max(0, len(to) - TO_MAX),
            "re": re_, "urgent": rec.get("urgent", False), "kind": kind, "text": logread.text(text, TEXT_MAX),
            "subject": " ".join(sub.split())[:SUBJECT_MAX] if isinstance(sub, str) and sub.strip() else None,
            "needs_reply": [x for x in need if _str(x)][:TO_MAX] if isinstance(need, list) else [],
            "from_plans": _plan_ids(rec.get("from_plans")), "_keys": keys, "_names": names}


def _sig(fl):
    """The store files' (path, size, mtime, inode): a cache key that changes with every write or rotation."""
    sig = []
    for _fid, p in fl:
        try:
            st = os.stat(p)
            sig.append((p, st.st_size, st.st_mtime_ns, st.st_ino))
        except OSError:
            pass
    return sig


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
    sig = _sig(fl)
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


def _store():
    """-> (threads newest activity first, skipped, more, rows oldest first) of the store's newest STORE_MAX bytes; built again only when
    a store file's size, mtime or inode changed (a poll of an unchanged store reads no message)."""
    fl = files()
    sig = _sig(fl)
    with _index_lock:
        hit = _threads.get("v")
        if hit and hit[0] == sig:
            return hit[1]
    rows, skipped, more, budget = [], 0, False, STORE_MAX
    for _fid, p in fl:
        if budget <= 0:                                   # read_back with no budget left: one empty "too long" item
            more = True
            break
        items, used, rest = logread.read_back(p, None, budget)
        budget -= used
        for _r, raw in items:
            r = row(raw) if raw is not None else {"skip": True}
            if r.get("skip"):
                skipped += 1
            else:
                rows.append(r)
        if rest is not None:
            more = True
            break
    rows.reverse()                                        # oldest first: a thread's messages in the order written
    value = (_group(rows), skipped, more, rows)
    with _index_lock:
        _threads["v"] = (sig, value)
        _threads.pop("a", None)
    return value


def _anchor(r):
    """A message's anchor ("orch:" + 16 hex of its ts and id): page 1's "start", sent back for pages 2..N."""
    return "orch:" + hashlib.sha256(f"{r['at']}\0{r['id']}".encode("utf-8", "replace")).hexdigest()[:16]


def _anchored(threads, rows, start):
    """The threads as of the message `start` names (the newest of page 1): only messages up to it (the last one so
    named), so pages 2..N keep page 1's order whatever arrived meanwhile. An anchor not read (rotated away, or
    from before a restart that lost nothing): the live order."""
    if not rows or _anchor(rows[-1]) == start:
        return threads
    with _index_lock:
        hit = _threads.get("a")
        if hit and hit[0] is rows and hit[1] == start:
            return hit[2]
    i = next((i for i in range(len(rows) - 1, -1, -1) if _anchor(rows[i]) == start), None)
    out = threads if i is None else _group(rows[:i + 1])
    with _index_lock:
        _threads["a"] = (rows, start, out)
    return out


def _group(rows):
    """Messages (oldest first) -> threads: a root (`re` null, or its parent not in what was read) and every reply
    under it, however deep (a cycle of replies: its oldest member is the root). Newest activity first."""
    byid, root_of, pos = {}, {}, {}
    for n, r in enumerate(rows):
        byid.setdefault(r["id"], r)
        pos[id(r)] = n

    def root(r):
        path, on, cur = [], set(), r
        while cur["id"] not in root_of and id(cur) not in on and cur["re"] in byid and len(path) < DEPTH_MAX:
            path.append(cur)
            on.add(id(cur))
            cur = byid[cur["re"]]
        if cur["id"] in root_of:
            top = root_of[cur["id"]]
        elif id(cur) in on:                               # a cycle of replies: its oldest member roots it
            top = min(path[next(i for i, x in enumerate(path) if x is cur):], key=lambda x: pos[id(x)])
        else:
            top = cur
        for x in path + [cur]:
            root_of.setdefault(x["id"], top)
        return top
    threads = {}
    for n, r in enumerate(rows):
        top = root(r)
        threads.setdefault(id(top), (top, []))[1].append((n, r))
    out = [_summary(top, msgs) for top, msgs in threads.values()]
    out.sort(key=lambda t: t["_last"], reverse=True)
    return out


def _summary(top, msgs):
    """One thread's row: id (its root's), at (its last message's time), count, participants, subject, kind, urgent,
    waiting (who `needs_reply` names and has not replied yet); plus its messages and keys (`_` fields, not sent)."""
    ms = [r for _n, r in msgs]
    people = list(dict.fromkeys(lb for r in ms for lb in [_label(r)] + [logwho.stable_label(x) for x in r["to"]]
                                if lb != logwho.SYSTEM))
    replied = {r["from"] for r in ms if r is not top}
    subject = top["subject"] or _first_line(top["text"])
    return {"id": top["id"], "at": ms[-1]["at"], "first_at": top["at"], "count": len(ms), "kind": top["kind"],
            "urgent": any(r["urgent"] for r in ms), "subject": subject,
            "participants": people[:PEOPLE_MAX], "more_people": max(0, len(people) - PEOPLE_MAX),
            "waiting": [logwho.stable_label(x) for x in dict.fromkeys(top["needs_reply"]) if x not in replied],
            "_last": msgs[-1][0], "_msgs": ms, "_talk": any(r["kind"] == "msg" for r in ms),
            "_keys": set().union(*(r["_keys"] for r in ms)),
            "_names": set().union(*(r["_names"] for r in ms))}


def _first_line(text):
    line = next((x.strip() for x in (text or "").splitlines() if x.strip()), "")
    return line if len(line) <= SUBJECT_MAX else line[:SUBJECT_MAX - 1].rstrip() + "…"


def _public(t):
    return {k: v for k, v in t.items() if not k.startswith("_")}


def _label(r):
    return logwho.stable_label(r["from"], system=r["kind"] == "system")


def _message(r, byid, above, cache):
    """A thread's message as sent: its fields (raw task ids in the text shown by short name), stable labels
    (`from_label`, `to_labels`), the sender's plan when it sent (`from_plan`), and `reply_to`: its parent's label,
    "" when the parent is `above` (the message directly above it in the thread) or not read."""
    out = {k: r[k] for k in ("id", "at", "from", "to", "more_to", "re", "urgent", "kind")}
    out["text"] = logwho.short_ids(r["text"], cache)
    out["from_label"], out["to_labels"] = _label(r), [logwho.stable_label(x) for x in r["to"]]
    fp = r.get("from_plans")
    out["from_plan"] = "" if r["kind"] == "system" else logwho.plans_named(fp, cache) if fp is not None \
        else logwho.plan_at(r["from"], r["at"], cache)
    parent = byid.get(r["re"]) if r["re"] else None
    out["reply_to"] = "" if parent is None or parent is above else _label(parent)
    return out


def _row(t, cache):
    """A list row as sent: the thread's fields, its subject by short names, and `preview`: its newest message an
    orchestrator wrote (as `_message`, the text's first line), or None."""
    out = dict(_public(t), subject=logwho.short_ids(t["subject"], cache), preview=None)
    ms = t["_msgs"]
    n = next((n for n in range(len(ms) - 1, -1, -1) if ms[n]["kind"] == "msg"), None)
    if n is not None:
        byid = {r["id"]: r for r in reversed(ms)}
        out["preview"] = _message(ms[n], byid, ms[n - 1] if n else None, cache)
        out["preview"]["text"] = _first_line(out["preview"]["text"])
    return out


def query(key, cursor=None, level="", by="", q="", number=1, thread="", notices=False):
    """One page of conversations of `key` (PAGE per page, at most WINDOW // PAGE pages), newest activity first:
    {"lines": thread rows, "page", "pages", "total", "per_page", "older": None, "start" (page 1's newest message:
    `cursor` for pages 2..N, which then group only messages up to it: nothing shifts, repeats or is skipped), "hidden": 0,
    "hidden_progress": 0, "skipped", "more" (the store holds older messages than were read), "stream", "key", "name",
    "view": "threads", "who" (`logwho.who_table`)}. With `thread` (a root id): {"thread": its row plus "messages",
    oldest first (its newest THREAD_SHOW_MAX), "more" (older ones left out)} instead. Filters: `level=urgent` (a
    thread with an urgent message), `by` (a sender, raw or label, substring), `q` (subject, senders, recipients,
    texts). Only conversations an orchestrator wrote in (a `msg` at any depth) unless `notices`; `total` and `pages`
    count what is listed; `?thread=` opens any. Labels: `logwho.stable_label` / `plan_at` / `short_ids`. BadRequest
    for an unknown key, level, cursor (only a "start" this answers is one), page or thread."""
    level, by, q = (level or "").lower(), (by or "").lower(), (q or "").lower()
    if level not in ("", "urgent"):
        raise logread.BadRequest("bad level")
    if not KEY_RE.fullmatch(key or ""):
        raise logread.BadRequest("unknown repo")
    if cursor and not ANCHOR_RE.fullmatch(cursor):
        raise logread.BadRequest("bad cursor")
    threads, skipped, more, rows = _store()
    with _index_lock:                       # a page 2..N asked by number alone: as of the last page 1 answered
        if not thread and not cursor and number > 1:
            cursor = _threads.get("last")
        start = cursor or (_anchor(rows[-1]) if rows else None)  # pages 2..N: the anchor they came with
        if not thread and number == 1 and start:
            _threads["last"] = start
    if cursor and not thread:
        threads = _anchored(threads, rows, cursor)
    mine = threads if key == ALL else [t for t in threads if key in t["_keys"]]
    name = {ALL: "all messages", APP: "apps"}.get(key)
    if name is None:
        name = next((n for t in mine for n in t["_names"] if key_of(n) == key), None) or _find_name(key)
        if name is None:
            raise logread.BadRequest("unknown repo")
    out = {"stream": "orch", "key": key, "name": name, "skipped": skipped, "more": more}
    if thread:
        t = next((t for t in mine if t["id"] == thread), None)
        if t is None:
            raise logread.BadRequest("unknown thread")
        byid = {}
        for r in t["_msgs"]:
            byid.setdefault(r["id"], r)
        cache, lo = {}, max(0, len(t["_msgs"]) - THREAD_SHOW_MAX)
        ms = t["_msgs"][lo:]
        above = [t["_msgs"][lo - 1] if lo else None] + ms[:-1]
        out["thread"] = dict(_row(t, cache), messages=[_message(r, byid, a, cache) for r, a in zip(ms, above)],
                             more=len(t["_msgs"]) - len(ms))
        return out

    def match(t):
        if level and not t["urgent"]:
            return False
        if by and not any(by in r["from"].lower() or by in _label(r).lower() for r in t["_msgs"]):
            return False
        return not q or q in (t["subject"] or "").lower() or any(
            q in f"{r['from']} {' '.join(r['to'])} {r['text']}".lower() for r in t["_msgs"])
    mine = mine if notices else [t for t in mine if t["_talk"]]
    hits = [t for t in mine if match(t)] if (level or by or q) else mine
    per, cap = logread.PAGE, logread.WINDOW // logread.PAGE
    pages = max(1, min(cap, -(-len(hits) // per)))
    lo = (number - 1) * per
    cache = {}
    out.update(lines=[_row(t, cache) for t in hits[lo:lo + per]], page=number, pages=pages, total=min(len(hits), cap * per),
               per_page=per, older=None, start=start, read=0, hidden=0, hidden_progress=0, view="threads",
               who=logwho.who_table())
    out["more"] = more or len(hits) > cap * per
    return out


def _find_name(key):
    """A repo key in no thread read: its name from the index (its newest INDEX_MAX bytes), else None."""
    for r in index_entry()["repos"]:
        if r["key"] == key:
            return r["name"]
    return None
