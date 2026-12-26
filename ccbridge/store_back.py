# -*- coding: utf-8 -*-
"""The old layout of the store as it is now (docs/design/STORE.md 4, "The way back"): `ccbridge store export DIR`, step "export" of `store_off`, and what
`store_again` compares the files with. `store_export.Old` gives back what an import took in; here is what the store's own work adds or changes:

- **Hidden tasks** (a forgotten repository, a start undone) have no folder in the old layout: they and what hangs on them stay in the rows.
- **Log lines**: an event `ccbridge log` wrote, of a kind the files keep (`logs.READ`), is a line of its repository's day file.
- **What the import kept as a file beside the rows** (reading marks, Eureka's waits and billing, relayed turns) is that file only as long as the row
  has not changed since; else it is made from the row.
- **A reader's mark** in the files is an inode and an offset, so `orch/reads.json` is written last, for the message files as they will lie (`write`).
- A file that went away while the store was off (`GONE`: a day file that `cleanup` removed) is not made again.
`Live.left` counts the events the old layout has no line for."""
import contextlib
import datetime
import hashlib
import os
import re

from . import config, eureka_docs, eureka_ids, logs, orch_ident, repoid_rows, store, store_export, store_files, store_import, store_load, store_load_more, store_people
from .store_load import KEEP, KEYS, TABLES, WHO

READS, RELAYED = "orch/reads.json", "overview/relayed.json"
GONE, KEPT = "gone", "kept"             # `imports.target` of a path that is no file any more; KEPT: the store's rows stay all the same (`--keep`)
AFTER, ROOM = 10 ** 9, 10 ** 7          # numbers of lines that came after the first import: AFTER + the event's id * ROOM (+ the line in its file)
HOME = store_import.HOME


def rows(r):
    """{table: rows} of the whole store, for `Live`."""
    order = {"notes": "id", "decisions": "rev"}
    out = {t: r.all(f"SELECT {'*' if t != 'jobs' else 'id, task_id, state, doc, result'} FROM {t} ORDER BY {order.get(t, ', '.join(KEYS[t]))}")
           for t in TABLES if t not in ("events", "messages")}
    out["events"] = r.all("SELECT * FROM events WHERE starts_with(ref, 'import:') OR starts_with(ref, 'log:') AND kind = ANY(%(k)s) ORDER BY id", {"k": list(logs.READ)})
    out["messages"] = r.all("SELECT m.*, e.tx::text AS tx, e.id AS place FROM messages m LEFT JOIN events e ON e.ref = 'msg:' || m.id "
                            "ORDER BY e.tx NULLS FIRST, e.id, m.at, m.id")
    return out


def imports(r, source=HOME):
    """{path: the newest `imports` row}, also of the paths that are gone."""
    return {x["path"]: x for x in r.all("SELECT DISTINCT ON (path) path, rev, sha256, bytes, rows, target FROM imports WHERE source = %(s)s ORDER BY path, rev DESC",
                                        {"s": source})}


def halves():
    """{name: document} of the brake's 0600 files."""
    from . import store_brake
    out = {}
    for p in ("pause.json", "stopall.json"):
        f = store_brake._path(store_load_more.spec(p), "private", WHO)
        out[f.name] = store_brake._load(f)
    return out


def last():
    """(run, folder of what it replaced) of the `store off` that switched the store off, ("", "") when none did: a switch to `on` empties it."""
    run, _, name = str(config.load().get("store_off") or "").partition(" ")
    return run, name


def read(r):
    """The `Live` of an open transaction."""
    all_, had = rows(r), imports(r)
    n = r.one("SELECT count(*) AS n FROM events WHERE ref IS NULL OR NOT starts_with(ref, 'import:') AND NOT starts_with(ref, 'msg:') AND NOT starts_with(ref, 'ask:') "
              "AND NOT starts_with(ref, 'req-ask:') AND NOT (starts_with(ref, 'log:') AND kind = ANY(%(k)s))", {"k": list(logs.READ)})["n"]
    live = Live(all_, had, halves())
    live.left = n
    return live


def pane_id(path):
    """`repoid.pane_id` of a further clone."""
    return hashlib.sha256(f"{path}\0clone".encode("utf-8", "surrogateescape")).hexdigest()[:12]


def number(ref):
    """The line's number in an `import:` ref; 0: none."""
    n = (ref or "").rpartition(":")[2]
    return int(n) if n.isdigit() else 0


class Live(store_export.Old):
    def __init__(self, all_, had, private):
        hidden = {t["id"] for t in all_["tasks"] if t["hidden_at"] is not None}
        here = dict(all_, tasks=[t for t in all_["tasks"] if t["id"] not in hidden])
        for table, key in (("texts", "owner"), ("notes", "owner"), ("decisions", "task_id")):
            here[table] = [x for x in all_[table] if x[key] not in hidden]
        here["merge_queue"] = [x for x in all_["merge_queue"] if x["task_id"] not in hidden]
        self.hidden, self.had, self.of_line, self.marks = hidden, had, {}, {}
        super().__init__(here, {p: x["target"] for p, x in had.items() if x["target"] not in (GONE, KEPT)}, private=private)
        self._relayed()
        self._eureka_docs()
        self._reads()
        for p, x in had.items():
            if x["target"] == GONE and p.startswith(("jobs/", "logs/")) and not p.endswith("/repo.json"):
                self.files.pop(p, None)
        days = {p.rpartition("/")[0] for p in self.files if p.startswith("logs/") and p.endswith(".jsonl")}
        for p, x in had.items():                                # it went with the last day file, and comes back with a new one
            if x["target"] == GONE and p.startswith("logs/") and p.endswith("/repo.json") and p.rpartition("/")[0] not in days:
                self.files.pop(p, None)
        for p in [p for p in self.files if p.startswith("tasks/") and p.split("/")[1] in hidden]:
            del self.files[p]

    # which rows a file's lines are, for `--take`
    def texts(self):
        super().texts()
        for r in self.rows["notes"]:
            at = self._line(r["ref"]) if r["book"] == "unreadable" else None
            if at:
                self.of_line.setdefault(at[0], []).append(("notes", r["id"]))

    def logs(self):
        path, keep = {}, self.rows
        for r in self.rows["repos"]:
            log = r["doc"].get("log")
            path[r["key"]] = (log.get("repo") if isinstance(log, dict) else None) or r["path"]
        mine = [e for e in self.rows["events"] if (e["ref"] or "").startswith("log:")]
        self.rows = dict(keep, events=[e for e in self.rows["events"] if not (e["ref"] or "").startswith("log:")])
        super().logs()
        self.rows = keep
        for e in self.rows["events"]:
            at = self._line(e["ref"])
            if at:
                self.of_line.setdefault(at[0], []).append(("events", e["id"]))
        for e in mine:
            key, at = e["repo"], e["at"].astimezone()
            if not key:
                continue
            p = f"logs/{key}/{at:%Y-%m-%d}.jsonl"
            d = {"at": at.isoformat(timespec="seconds"), "repo": path.get(key, key), "level": e["level"], "source": {"merge_queue": "mergeq", "ccbridge": "ccbridge"}.get(
                e["from_role"], "claude"), "msg": e["text"], "by": e["actor"], "kind": e["kind"]}
            if e["task_id"] or e["plan_id"]:
                d["about"] = e["task_id"] or e["plan_id"]
            self._put_line(p, AFTER + e["id"] * ROOM, d)
            self.of_line.setdefault(p, []).append(("events", e["id"]))
            self.files.setdefault(f"logs/{key}/repo.json", {"repo": path.get(key, key), "name": os.path.basename(path.get(key, key))})

    def messages(self):
        super().messages()
        at = (self.kept.get(store_load.MESSAGES_AT) or {}).get("")          # lines nobody can read whose file was rotated: {ref: [path, number]}
        for r in self.rows["notes"] if at else ():
            to = at.get(r["ref"])
            was = self._line(r["ref"]) if to else None
            if was and tuple(to) != was:
                self.files[was[0]].remove((was[1], r["body"]))
                if not self.files[was[0]]:
                    del self.files[was[0]]
                self._put_line(*to, r["body"])

    def _fresh(self, key, path):
        """Has the row `key` changed since the import that kept the file `path` beside it?"""
        at = {r["key"]: r["updated"] for r in self.rows["kv"]}
        return at.get(key) != at.get(KEEP + path)

    def _relayed(self):
        new = {m["relay_turn"]: m["id"] for m in self.rows["messages"] if m["relay_turn"]}
        doc = self.files.get(RELAYED)
        sent = dict(doc["sent"]) if isinstance(doc, dict) and isinstance(doc.get("sent"), dict) else {}
        was = {i for ms in (self.kept.get(store_load.MESSAGES_AT) or {}).values() if isinstance(ms, list) for i, _n in ms}
        more = {t: i for t, i in new.items() if t not in sent and i not in was}
        if more:
            self.files[RELAYED] = dict(doc or {"v": 1}, sent=dict(sent, **more))

    # --- Eureka's documents, whose keys are a person and a pane where the files have a folder ------------------------------
    def _panes(self):
        out, here = {}, repoid_rows.machine()
        for r in self.rows["repos"]:
            mine = [c["path"] for c in r["doc"].get("clones") or () if c.get("machine") == here and c.get("path")]
            for i, p in enumerate(mine or [r["path"]]):
                out[r["key"] if not i else pane_id(p)] = p
        return out

    def _eureka_docs(self):
        panes = self._panes()

        def entries(key, cut):
            """(folder, what follows, value); of a pane whose folder nobody knows any more there is nothing to say."""
            for k, v in (self.kv.get(key) or {}).items():
                name, _, rest = k.partition(cut)
                path = panes.get(name.partition("/")[2])
                if path:
                    yield path, rest, v
        for key, p, make in (
                (eureka_docs.SCHED, "eureka/sched.json", lambda k: {f"{a}#{b}": v for a, b, v in entries(k, "#")}),
                (eureka_docs.CLOSED, "eureka/sched_closed.json", lambda k: {f"{a}#{b}": v for a, b, v in entries(k, "#")}),
                (eureka_docs.ENDED, "eureka/sched_ended.json", lambda k: [[a, int(b) if b.isdigit() else b, v] for a, b, v in entries(k, "#")]),
                (eureka_docs.BILLING, "eureka_billing.json", lambda k: {f"{a}|{b}": v for a, b, v in entries(k, "|")})):
            if self._fresh(key, p):
                self.files.pop(p, None)
                if key in self.kv:
                    self.files[p] = make(key)
        waits = {k: d for k, d in self.kv.items() if k.startswith(eureka_docs.WAIT) and isinstance(d, dict)}
        for p in [p for p in self.files if p.startswith("eureka/pane_wait/")]:
            d = self.files[p]
            same = [k for k, w in waits.items() if isinstance(d, dict) and all(w.get(x) == d.get(x) for x in ("repo", "task", "since"))
                    and w.get("pid", eureka_ids.SHARED) == d.get("pid", eureka_ids.SHARED)]
            if not same and isinstance(d, dict) and isinstance(d.get("repo"), str) and isinstance(d.get("task"), str):
                del self.files[p]
            for k in same:
                del waits[k]
        for d in waits.values():
            pid = d.get("pid", eureka_ids.SHARED)
            seed = d["repo"] + ("" if pid == eureka_ids.SHARED else "\0" + eureka_ids.norm(pid))
            self.files[f"eureka/pane_wait/{hashlib.sha256(seed.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}.json"] = {
                k: d[k] for k in ("repo", "task", "since", "pid") if k in d and (k != "pid" or pid != eureka_ids.SHARED)}

    # --- reading marks -----------------------------------------------------------------------------------------------------
    def _reads(self):
        """`marks` {identity: (message file, offset)}; `same_reads`: nobody read since the import."""
        inbox = [r for r in self.rows["cursors"] if r["reader"].partition("/")[2].startswith("inbox/") and r["last_tx"] is not None]
        kept = next((r["updated"] for r in self.rows["kv"] if r["key"] == KEEP + READS), None)
        self.same_reads = READS in self.files and all(r["at"] == kept for r in inbox)
        order = sorted((p for p in self.files if re.fullmatch(r"orch/messages(-[^/]+)?\.jsonl", p)), key=store_load_more.in_time)
        place = {m["id"]: (int(m["tx"] or 0), m["place"] or 0) for m in self.rows["messages"]}
        lines, last = [], None
        for p in order:
            off, body = 0, self.files[p]
            for _n, v in sorted(body, key=lambda x: x[0]) if isinstance(body, list) else ():
                end = off + len(store_export.Lines([(0, v)]).text().encode("utf-8"))
                lines.append((p, off, v.get("id") if isinstance(v, dict) else None))
                off = end
            last = (p, off)
        for r in inbox if last else ():
            read_to = (int(r["last_tx"]), r["last_id"] or 0)
            seen = set((r["doc"] or {}).get("seen") or ())
            self.marks[r["reader"].partition("/inbox/")[2]] = next(
                ((p, off) for p, off, i in lines if i in place and place[i] > read_to and i not in seen), last)


def write(live, dest, home=None):
    """The files into the empty folder `dest`. `home`: the folder they go to later, where a message file with the same content stays the one it is; None:
    the marks are for `dest` itself. -> how many"""
    marks = live.files.pop(READS, None)
    store_export.write(live, dest)
    if home is not None or not live.same_reads:
        def ino(p):
            new = os.path.join(dest, p)
            with contextlib.suppress(OSError):
                old = os.path.join(home, p) if home else None
                if old and not os.path.islink(old) and store_files.digest(old) == store_files.digest(new):
                    return os.stat(old).st_ino
            return os.stat(new).st_ino
        inos = {p: ino(p) for p in {p for p, _off in live.marks.values()}}
        marks = {me: {"ino": inos[p], "off": off} for me, (p, off) in sorted(live.marks.items())} or None if live.marks or marks is None else {}
    if marks is not None:
        live.files[READS] = marks
        store_export.put(live, dest, READS)
    return len(live.files)


def export(dest, say=print):
    """`ccbridge store export DIR`: the old layout of the whole store, into an empty folder."""
    with store.reader() as r:
        live = read(r)
        authors = store_people.old_authors(r, config.load()["people"])
    if authors:
        live.files["config.json"] = {"people": authors}         # the one key of it that the store has taken over
    n = write(live, os.path.abspath(os.path.expanduser(dest)))
    say(f"{n} files written to {dest}")
    if live.left:
        say(f"not in them: {live.left} events the store wrote itself; the old layout has no line for those")
    return 0


def today(home, base):
    """`<base>-<today>`, with `-2`, `-3` ... when that is there: nothing of a day is overwritten."""
    n, name = 1, f"{base}-{datetime.date.today():%Y-%m-%d}"
    first = name
    while os.path.lexists(os.path.join(home, name)):
        n += 1
        name = f"{first}-{n}"
    return name
