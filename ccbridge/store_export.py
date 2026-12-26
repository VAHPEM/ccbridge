# -*- coding: utf-8 -*-
"""The old layout made from the rows of the store (docs/design/STORE.md 4, proof "round trip"), and its comparison with the files that were taken in.

- `Old(rows, ...)`: `.files` {path: a JSON value, or a text (`str`), or `Lines` of a JSONL file}, for the files whose fate is `table`. The import calls it on
  the rows it has just read back from its own transaction, a dry run on the rows in memory, `ccbridge store export DIR` on the whole store.
- `compare(files, read, old)` -> (what may differ and does {what: how often}, [paths that differ and must not]). Texts and books: byte for byte. JSON: equal
  as parsed. The two sides are read by the same small functions here, not by the loaders. A path is named, never a content.
- Rows written since the import that the old layout has another shape for (events of the store's own) are not given back: `Old.left` counts them."""
import contextlib
import copy
import datetime
import json
import os

from . import mergeq, orch_ident, repoid_rows, store_eureka, store_merge, store_messages, store_tasks
from . import store_load_more as more
from .store_load import ENV, ENVS, JOB_ACTIVE, KEEP, MESSAGES_AT, RENAMED, STATES, Stop, parse, when

WHO = orch_ident.FIRST
EMPTY = {"decisions": {"v": 1, "steps": {}}, "names": {"v": 1, "items": {}}, "cards": {"v": 1, "conv": {}}, "bg": {}, "ids": {}, "repos": {"repos": {}}, "book": "",
         "observations": "", "log": "", "messages": "", "queue_log": ""}           # what a file without a row was
ADDED = "repos.json: repositories the list lacked"


class Lines(list):
    """A JSONL file: [(number in its file, a value or the raw text)]."""

    def text(self):
        return "".join((v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)) + "\n" for _n, v in sorted(self, key=lambda x: x[0]))


def iso(at):
    return at.astimezone().isoformat() if isinstance(at, datetime.datetime) else at


class Old:
    def __init__(self, rows, paths, source="home", foreign=False, private=None):
        """`rows` {table: [row]} in their order, `paths` {path: kind} that were taken in, `private` {name: document} of the brake's 0600 files."""
        pre = KEEP + f"{source}/" * foreign
        self.foreign, self.rows, self.source, self.private, self.files, self.left = foreign, rows, source, private or {}, {}, 0
        self.short = []                         # the brake's documents of which a private part is nowhere
        self.kv = {r["key"]: r["doc"] for r in rows["kv"]}
        self.kept = {k[len(pre):]: d for k, d in self.kv.items() if k.startswith(pre) and (foreign or not k.startswith(KEEP + "/"))}
        self.cursors = {r["reader"]: r["doc"] for r in rows["cursors"]}
        for fn in (self.repos, self.tasks, self.texts, self.jobs, self.logs, self.messages, self.places, self.eureka, self.queues):
            fn()
        if foreign:
            from . import store_foreign
            self.files = store_foreign.back(self.files, self.kept)
        for p, d in self.kept.items():
            if p not in (JOB_ACTIVE, MESSAGES_AT, RENAMED, STATES):
                self.files[p] = d + "\n" if isinstance(d, str) else d
        for p, kind in paths.items():
            if p not in self.files and kind in EMPTY:
                self.files[p] = EMPTY[kind]

    def _group(self, table, key):
        out = {}
        for r in self.rows[table]:
            out.setdefault(r[key], []).append(r)
        return out

    def _line(self, ref):
        """(path, number) of a row's `ref`, None when it is not of this source."""
        head = f"import:{self.source}:"
        if not (ref or "").startswith(head):
            return None
        p, _, n = ref[len(head):].rpartition(":")
        return (p, int(n)) if n.isdigit() else None

    def _put_line(self, p, n, v):
        self.files.setdefault(p, Lines()).append((n, v))

    def repos(self):
        if self.foreign:                                        # its files are kept: a row may be the home's own
            return
        rows = {}
        for r in self.rows["repos"]:
            d = dict(r["doc"])
            log = d.pop("log", None)
            if log is not None:
                self.files[f"logs/{r['key']}/repo.json"] = log
            rows[r["key"]] = d
        if rows:
            self.files["repos.json"] = {"repos": rows}

    def tasks(self):
        for r in self.rows["tasks"]:
            d = dict(r["doc"])
            need = d.pop(store_tasks.NEED, None)
            self.files[f"tasks/{r['id']}/task.json"] = d
            if need is not None:
                self.files[f"tasks/{r['id']}/review_need.json"] = need
        for tid, rows in self._group("decisions", "task_id").items():       # in the order they were made: the last one counts
            self.files[f"tasks/{tid}/decisions.json"] = {"v": 1, "steps": {r["step"]: r["doc"] for r in rows}}

    def texts(self):
        goals, reqs = {r["id"] for r in self.rows["goals"]}, {r["id"] for r in self.rows["reqs"]}
        files, books, rev = {v: k for k, v in store_tasks.TEXTS.items()}, {v: k for k, v in store_tasks.BOOKS.items()}, {}
        self.locked = set()
        for r in self.rows["texts"]:
            o, n = r["owner"], r["name"]
            p = (f"tasks/{o}/{files[n]}" if n in files else f"eureka/goals/{o}/{n}" if o in goals or o not in reqs and n in ("brief.md", "clarifications.md")
                 else f"eureka/reqs/{o}/{n}")
            if r["rev"] >= rev.get(p, 0):
                rev[p], self.files[p] = r["rev"], r["body"]
                (self.locked.add if r["locked"] else self.locked.discard)(p)
        parts = {}
        for r in self.rows["notes"]:
            if r["book"] == "unreadable":
                if at := self._line(r["ref"]):
                    self._put_line(*at, r["body"])
                continue
            p = f"eureka/reqs/{r['owner']}/observations.jsonl" if r["book"] == store_eureka.BOOK else f"tasks/{r['owner']}/{books[r['book']]}"
            parts.setdefault(p, []).append(r["body"])
        self.files.update((p, "".join(x)) for p, x in parts.items())

    def jobs(self):
        from . import store_jobs
        active = self.kept.get(JOB_ACTIVE) or {}
        for r in self.rows["jobs"]:
            d, at = dict(r["doc"]), f"jobs/{r['id']}/"
            stop, child = (d.pop(k, None) for k in ("stop_requested", "child_pid"))
            for k in store_jobs.HIDDEN:
                if k != "repo_id" or d.get(k) is None:          # which repository it was in: the import finds that no more once the folder is gone
                    d.pop(k, None)
            state = active.get(r["id"], r["state"]) if r["state"] == "lost" else r["state"]
            if state is not None:
                d["status"] = state
            self.files[at + "meta.json"] = d
            if r["result"] is not None:
                self.files[at + "result.json"] = r["result"]
            if stop is not None:
                self.files[at + "stop.requested"] = f"{stop}\n"
            if child is not None:
                self.files[at + "child.pid"] = f"{child}\n"

    def logs(self):
        path = {}
        for r in self.rows["repos"]:
            log = r["doc"].get("log")
            path[r["key"]] = (log.get("repo") if isinstance(log, dict) else None) or r["path"]
        for e in self.rows["events"]:
            at = self._line(e["ref"])
            if at is None:
                self.left += not (e["ref"] or "").startswith((store_messages.REF, "ask:", "req-ask:", "import:"))
            elif at[0].startswith("mergeq/"):
                self._put_line(*at, f"{iso(e['at'])} {e['text']}")
            else:
                d = {"at": iso(e["at"]), "repo": path.get(e["repo"], e["repo"]), "level": e["level"], "source": "mergeq" if e["from_role"] == "merge_queue" else "claude",
                     "msg": e["text"], "by": e["actor"]}
                if e["kind"] != "system":
                    d["kind"] = e["kind"]
                if e["task_id"] or e["plan_id"]:
                    d["about"] = e["task_id"] or e["plan_id"]
                self._put_line(*at, d)

    def messages(self):
        where = {i: (p, n) for p, ms in (self.kept.get(MESSAGES_AT) or {}).items() if p for i, n in ms}
        for k, m in enumerate(self.rows["messages"]):
            self._put_line(*where.get(m["id"], ("orch/messages.jsonl", 10 ** 9 + k)), m["doc"])

    def places(self):
        for p, name in more.CURSORS.items():
            if f"{WHO}/{name}" in self.cursors:
                self.files[p] = self.cursors[f"{WHO}/{name}"]
        cards = {}
        for reader, d in self.cursors.items():
            person, _, name = reader.partition("/")
            if person == WHO and name.startswith("watch/"):
                self.files[name + ".json"] = d
            elif person == WHO and name.startswith("rules/"):
                cards[name[len("rules/"):]] = d
        if cards:
            self.files["rulecards.json"] = {"v": 1, "conv": cards}
        for p, key in more.DOCS.items():
            if key in self.kv:
                self.files[p] = self.kv[key]
        for key, d in self.kv.items():
            if key.startswith("ab."):
                self.files[f"ab/{key[3:]}.json"] = d
        for p in ("pause.json", "stopall.json"):
            s = more.spec(p)
            row = self.kv.get(f"{WHO}/{s[0]}")
            if row is not None:
                from . import store_brake
                f = self.private.get(row.get("private")) or {}
                self.files[p], ok = store_brake._whole(s, row, (f.get("old"), f.get("doc")))        # "old": of a change nobody confirmed (`store_brake.view`)
                self.short += [] if ok else [p]
        if self.rows["names"]:
            self.files["names.json"] = {"v": 1, "items": {r["item_id"]: {k: v for k, v in r["doc"].items() if k != "origin"} for r in self.rows["names"]}}

    def eureka(self):
        n = {r["name"]: r["next"] - 1 for r in self.rows["counters"] if r["name"] in store_eureka.TABLES}
        if n:
            self.files["eureka/ids.json"] = n
        for kind, table in store_eureka.TABLES.items():
            for r in self.rows[table]:
                self.files[f"eureka/{table}/{r['id']}/{kind}.json"] = {k: v for k, v in r["doc"].items() if k != store_eureka.KEY}
        for rid, rows in self._group("bg_runs", "req_id").items():
            self.files[f"eureka/reqs/{rid}/bg.json"] = {r["name"]: r["doc"] for r in rows}

    def queues(self):
        queue, batches = self._group("merge_queue", "repo"), self._group("merge_batches", "repo")
        for key, head in self.kv.items():
            if not key.startswith(store_merge.HEAD) or not isinstance(head, dict):
                continue
            rid = key[len(store_merge.HEAD):]
            q = [{"task": r["task_id"], "batch": r["batch_id"], "rank": r["priority"], "doc": r["doc"]}
                 for r in sorted(queue.get(rid, ()), key=lambda r: (-r["priority"], r["enqueued"], r["task_id"]))]
            b = [{"id": r["id"], "open": r["ended"] is None, "doc": r["doc"]} for r in batches.get(rid, ()) if r["ended"] is None or r["id"] in head["kept"]]
            row = {"doc": json.dumps(head), "queue": json.dumps(q), "batches": json.dumps(b)}
            self.files[f"mergeq/{head['name']}/state.json"] = store_merge._Look(row).state()


# --- other names for ids that two sources have --------------------------------------------------------------------------
def rename(v, ids):
    """`v` with every text (also a key) that is one of `ids` replaced."""
    if isinstance(v, str):
        return ids.get(v, v)
    if isinstance(v, dict):
        return {ids.get(k, k): rename(x, ids) for k, x in v.items()}
    if isinstance(v, Lines):
        return Lines((n, x if isinstance(x, str) else rename(x, ids)) for n, x in v)
    return [rename(x, ids) for x in v] if isinstance(v, list) else v


# --- the comparison ----------------------------------------------------------------------------------------------------
def _log(ln, allowed, p):
    try:
        d = parse(ln)
    except (ValueError, RecursionError):
        return ln
    at = when(d.get("at")) if isinstance(d, dict) else None
    if at is None:
        return d
    if d.get("kind") == "progress":
        allowed["progress lines"] = allowed.get("progress lines", 0) + 1
        return None
    return (at, d.get("level", "info"), d.get("kind") or "system", d["msg"][:500] if isinstance(d.get("msg"), str) else None)


def _queue_log(ln, _allowed, _p):
    at, _, text = ln.partition(" ")
    return (when(at), store_tasks.line(text)) if when(at) and text.strip() else ln


def _message(ln, _allowed, _p):
    try:
        return parse(ln)
    except (ValueError, RecursionError):
        return ln


LINES = {"log": _log, "queue_log": _queue_log, "messages": _message}


def _without_env(recs, allowed):
    out = []
    for d in recs:
        gone = [k for k in ENVS if isinstance(d, dict) and k in d]
        if gone:
            allowed[ENV] = allowed.get(ENV, 0) + len(gone)
        out.append({k: v for k, v in d.items() if k not in ENVS} if isinstance(d, dict) else d)
    return out


def _value(kind, p, d, allowed):
    """The original's document as the rows can say it; each thing they leave out is counted."""
    if kind == "job":
        return _without_env([d], allowed)[0]
    if kind == "bg":
        return dict(zip(d, _without_env(d.values(), allowed)))
    if kind == "repos":
        return repoid_rows.own(d["repos"])
    if kind == "queue":
        return dict(mergeq._empty(), **d)
    if kind == "brake":
        return more.spec(p)[1](d)
    if p == more.NOTREC and more.quiet_notrec(d) != d:
        allowed["commands of launchd jobs left out"] = 1
        return more.quiet_notrec(d)
    return dict({"v": 1}, **d) if kind in ("decisions", "names", "cards") else d


def compare(files, read, old):
    """`files` {path: File} whose fate is a table, `read(path)` -> bytes, against `old` (`Old`). -> (allowed, differing paths)"""
    allowed, bad, mine = {}, [], dict(old.files)
    for p, f in files.items():
        raw = read(p)
        if f.kind == "suite" or f.kind == "brake" and old.foreign:
            what = more.SUITE if f.kind == "suite" else more.NOT_OURS
            allowed[what] = allowed.get(what, 0) + 1
            continue
        if p not in mine:
            bad.append(f"{p} (missing)")
            continue
        got = mine.pop(p)
        if f.kind in LINES:
            fn = LINES[f.kind]
            a = [x for x in (fn(ln, allowed, p) for ln in raw.decode("utf-8").split("\n") if ln.strip()) if x is not None]
            text = got.text() if isinstance(got, Lines) else got
            same = a == [fn(ln, {}, p) for ln in text.split("\n") if ln.strip()]
        elif f.kind in ("text", "book", "observations"):
            same = isinstance(got, str) and got.encode("utf-8") == raw
        elif f.kind in ("stop", "child"):
            same = isinstance(got, str) and got.strip() == raw.decode("utf-8").strip()
        else:
            d = _value(f.kind, p, parse(raw.decode("utf-8")), allowed)
            if f.kind == "job" and "repo_id" not in d:          # the import found it
                got = {k: v for k, v in got.items() if k != "repo_id"}
            if f.kind == "repos":
                got = {k: r for k, r in repoid_rows.own(copy.deepcopy(got["repos"])).items() if not r.get("import")}
            same = d == got
        if not same:
            bad.append(p)
    added = sum(1 for r in old.rows["repos"] if r["doc"].get("import"))
    if added and not old.foreign:
        allowed[ADDED] = added
    if "repos.json" not in files:
        mine.pop("repos.json", None)
    return allowed, bad + [f"{p} (nobody had it)" for p in mine]


# --- `ccbridge store export DIR` ----------------------------------------------------------------------------------------
def write(old, dest):
    """The files into the new, empty folder `dest` (0700, files 0600; a locked text 0400). -> how many."""
    os.makedirs(dest, mode=0o700, exist_ok=True)
    if os.listdir(dest):
        raise Stop(f"{dest} is not empty: nothing was written")
    os.chmod(dest, 0o700)
    for p in sorted(old.files):
        put(old, dest, p)
    return len(old.files)


def text(old, p):
    """The text of the file `p` of `old`."""
    v = old.files[p]
    if p == "repos.json":
        v = {"repos": {k: {x: y for x, y in r.items() if x != "import"} for k, r in v["repos"].items()}}
    return v if isinstance(v, str) else v.text() if isinstance(v, Lines) else json.dumps(v, indent=2, ensure_ascii=False) + "\n"


def put(old, dest, p):
    """One file of `old`, below `dest`."""
    to = dest
    for part in p.split("/")[:-1]:                              # each one 0700: `makedirs` gives its mode to the last only
        to = os.path.join(to, part)
        with contextlib.suppress(FileExistsError):
            os.mkdir(to, 0o700)
    with open(os.open(os.path.join(dest, p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400 if p in old.locked else 0o600), "w", encoding="utf-8", newline="") as fh:
        fh.write(text(old, p))
