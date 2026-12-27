# -*- coding: utf-8 -*-
"""What `ccbridge store import` does with a home whose store was off (docs/design/STORE.md 4, the table "changed while `store=off`"): the files were the truth
since `ccbridge store off`, so what changed in them is taken in, in one transaction, proved like the first import.

`Plan(r, ls, read, take, keep)` compares two sets of rows that the same loaders (`store_load`) make: of the files as they are, and of the old layout the
store gives now (`store_back`). A file with the hash in `imports` counts as unchanged and is read from the disk for both, so only a changed one can differ.

- A document: the row's columns that differ, `doc` key by key (what the store keeps beside the file's keys stays). A text: a new revision.
- A book or a log only grows: its first lines are the store's, the others become rows, whose number in `ref` puts them behind all the store has.
  The files of the messages are one book: they rotate into another name.
- A task folder that is gone: hidden, `forgotten`. A job or a day file that `cleanup` removed: the rows stay, the file is noted as `gone`.
- Everything else stops it by name; nothing is decided here. `--keep PATH`: the store's rows stay as they are. `--take PATH`: of a book or log, the lines the
  store does not have come in too; its own stay, because history is never changed. Each choice is a `decision` event.
Only a home that `store off` left is taken in (`away`): else the files are older than the store."""
import hashlib
import json
import os
import re

from . import store, store_back, store_eureka, store_export, store_fates, store_files, store_import, store_load, store_load_more, store_plans, store_tasks
from .store_load import KEEP, KEYS, MESSAGES_AT, TABLES, Stop

READS = store_back.READS
BOOKS = ("book", "observations")
GOES = ("log", "log_repo", "job", "result", "stop", "child", "suite", "kv", "cursor", "cards", "reads", "review_need", "brake")   # a file ccbridge itself removes
STAY = ("jobs", "events", "notes", "messages", "merge_batches", "texts", "findings")     # a row whose line or file is gone stays
UPSERT = ("kv", "counters")                                         # the store may have the key already
FILE = {"names": "names.json", "counters": "eureka/ids.json", "repos": "repos.json", "decisions": "tasks/{task_id}/decisions.json", "bg_runs": "eureka/reqs/{req_id}/bg.json",
        "goals": "eureka/goals/{id}/goal.json", "reqs": "eureka/reqs/{id}/req.json", "ideas": "eureka/ideas/{id}/idea.json", "tasks": "tasks/{id}/task.json"}
LINKS = {"plan_id": "tasks", "review_of": "tasks", "task_id": "tasks", "goal_id": "goals"}
LINED = (*BOOKS, "log", "queue_log", "messages")                    # `--take` adds lines
LINE, LOCKED, SAME_ID = "a line in it changed", "it is a locked text, which nobody can take in", "a message in it has another text under its old id, which nobody can take in"
CLOSE = {"ask:": ("task_id", "needs-ve"), "req-ask:": ("req_id", "question")}


def away(r):
    """Did `store off` give the state back to the files, and no import take it since?"""
    run = store_back.last()[0]                                  # an event alone may be of a run that was refused behind it
    if not run:
        return False
    got = r.one("SELECT (SELECT max(id) FROM events WHERE ref = %(r)s AND kind = 'system') AS off, "
                "(SELECT max(id) FROM events WHERE ref = 'import:home' OR starts_with(ref, 'again:home:')) AS taken", {"r": "store-off:" + run})
    return got["off"] is not None and got["off"] > (got["taken"] or 0)


def _key(t, r):
    return tuple(r[c] for c in KEYS[t])


class Plan:
    def __init__(self, r, ls, read, take=(), keep=()):
        self.r, self.ls, self.disk, self.read = r, ls, ls.of("table"), read
        self.live, had = store_back.read(r), store_back.imports(r)
        self.had, self.why, self.fresh, self.more, self.lead, self.first = had, {}, {}, [], {}, r.one("SELECT coalesce(max(id), 0) AS n FROM events")["n"]
        self.changed = sorted(p for p in set(self.disk) | {p for p, x in had.items() if x["sha256"]}
                              if p not in self.disk or self.disk[p].sha != (had.get(p) or {"sha256": None})["sha256"] or self._locked_now(p))
        take, keep = ([self._path(x) for x in xs] for xs in (take, keep))
        for x in (*take, *keep):
            if x not in self.changed:
                raise Stop(f"{store_files.show(x)} is no file that changed while the store was off; nothing was changed")
        if set(take) & set(keep):
            raise Stop("a file is taken or kept, not both; nothing was changed")
        self.take, self.keep = set(take), set(keep)
        self.stays = self.keep | {p for p, x in had.items() if x["target"] == store_back.KEPT and p not in self.changed}
        self.hidden = {p.split("/")[1] for p in self.changed if store_fates.fate(p)[1] == "task" and p not in self.disk} - {
            p.split("/")[1] for p in self.disk if p.startswith("tasks/")} - {p.split("/")[1] for p in self.keep if p.startswith("tasks/")}
        self._load()
        self._look()
        self._diff()

    def _path(self, x):
        """`x` as it is below the home; it may come with the home before it."""
        return os.path.relpath(x, self.ls.root) if os.path.isabs(x) else os.path.normpath(x)

    def _locked_now(self, p):
        return p.startswith("eureka/") and self.disk[p].kind == "text" and not self.disk[p].mode & 0o222 and p not in self.live.locked

    # --- the two sets of rows ------------------------------------------------------------------------------------------------
    def base(self, p):
        """The bytes of `p` as the store gives it; None: it has none."""
        return store_export.text(self.live, p).encode("utf-8") if p in self.live.files else None

    def _load(self):
        now, was, known = dict(self.disk), dict(self.disk), store_files.panes(self.ls.root)
        for p in {*self.changed, *self.stays}:
            raw = self.base(p) if p != READS else None
            was.pop(p, None)
            if raw is not None:
                d = self.disk.get(p)
                was[p] = store_files.File(p, "table", store_fates.fate(p)[1], len(raw), 0.0, 0o400 if p in self.live.locked else 0o600, d.ino if d else 0, None)
            if p in self.stays:
                now.pop(p, None)
                now.update({p: was[p]} if p in was else {})
        self.now = store_load.Load(store_import.HOME, now, lambda p: self.base(p) if p in self.stays else self.read(p), known)
        self.was = store_load.Load(store_import.HOME, was, lambda p: self.base(p) if p in self.stays or p in self.changed else self.read(p), known)

    # --- what the files' own rules say ---------------------------------------------------------------------------------------
    def _look(self):
        group = [p for p in self.changed if store_fates.fate(p)[1] == "messages" and p not in self.keep]
        if group:
            self._messages(group)
        for p in self.changed:
            kind, there = store_fates.fate(p)[1], p in self.disk
            if p in self.keep or kind == "messages":
                continue
            if not there:
                if kind not in GOES and not (p.startswith("tasks/") and p.split("/")[1] in self.hidden):
                    self.why[p] = "it is gone"
            elif kind == "text" and p in self.live.locked and self.base(p) != self.read(p):
                self.why[p] = LOCKED
            elif p in self.take and kind not in LINED:
                raise Stop(f"--take is for a book or a log, {store_files.show(p)} is none: its change comes in without a word; nothing was changed")
            elif kind in BOOKS or kind in ("log", "queue_log"):
                self._grew(p, kind)

    def _parts(self, p, kind, raw):
        """[(number, what is compared)] of a book's or a log's entries; the numbers are those in the `ref` of `store_load`."""
        text = raw.decode("utf-8")
        if kind in BOOKS:
            return list(enumerate(store_load.split_book(text) if kind == "book" else [x for x in re.split(r"(?<=\n)", text) if x], 1))
        fn = store_export.LINES[kind]
        return [(i, x) for i, x in ((i, fn(ln, {}, p)) for i, ln in store_load.lines(text)) if x is not None]

    def _new(self, was, now):
        """The entries of `now` behind those of `was`; None: an old one changed."""
        return now[len(was):] if [x for _i, x in now[:len(was)]] == [x for _i, x in was] else None

    def _missing(self, was, now):
        have, out = [x for _i, x in was], []
        for i, x in now:
            if x in have:
                have.remove(x)
            else:
                out.append((i, x))
        return out

    def _grew(self, p, kind):
        was, now = self._parts(p, kind, self.base(p) or b""), self._parts(p, kind, self.read(p))
        new = self._new(was, now)
        if new is None and kind in BOOKS and self.read(p).startswith(self.base(p)):         # words behind the last entry, without a head of their own
            new, tail = now[len(was):], now[len(was) - 1][1][len(was[-1][1]):]
            if kind == "book" and new and not tail.strip():     # the blank line before an entry is the new one's: so does `tasks.append` write it
                self.lead[p, new[0][0]] = tail
            else:
                self.more.append((p, len(was), tail))
        if new is None and p in self.take:
            if kind == "book":                                  # an entry whole, and not once more for the blank line behind it
                was, now = ([(i, x.rstrip("\n")) for i, x in xs] for xs in (was, now))
            new = self._missing(was, now)
            self.lead.update(((p, i), "\n") for i, _x in new if kind == "book")
        if new is None:
            self.why[p] = LINE
            return
        while kind == "book" and len(new) > 1 and not new[0][1].strip():
            self.lead[p, new[1][0]] = new[0][1]
            new = new[1:]
        self.fresh[p] = {i for i, _x in new}

    def _messages(self, group):
        def seq(paths, raw):
            return [((p, i), x) for p in sorted(paths, key=store_load_more.in_time) for i, x in self._parts(p, "messages", raw(p))]
        was = seq((p for p in self.live.files if store_fates.fate(p)[1] == "messages"), self.base)
        now = seq((p for p, f in self.now.files.items() if f.kind == "messages"), self.now.read)
        new = self._new(was, now)
        if new is None and all(p in self.take for p in group if p in self.live.files):
            new = self._missing(was, now)
        if new is None:
            self.why.update((p, LINE) for p in group if p in self.live.files and p not in self.take)
            return
        for (p, i), _x in new:
            self.fresh.setdefault(p, set()).add(i)
        self._places(now, {k for k, _x in new})

    def _places(self, now, new):
        """`MESSAGES_AT` has under "" where a line nobody can read is: its `ref` names the file it was in once."""
        at, order = (self.live.kept.get(MESSAGES_AT) or {}).get("") or {}, []
        for n in self.live.rows["notes"]:
            to = n["book"] == "unreadable" and (at.get(n["ref"]) or self.live._line(n["ref"]))
            if to and store_fates.fate(to[0])[1] == "messages":
                order.append(((store_load_more.in_time(to[0]), to[1]), n["ref"], n["body"]))
        old, place = sorted(order), {}
        bad = {(self.now_line(n["ref"])): n["body"] for n in self.now.rows["notes"] if n["book"] == "unreadable"}
        for k, _x in now:
            if k not in bad:
                continue
            i = next((i for i, o in enumerate(old) if o[2] == bad[k]), None) if k not in new else None
            place[self.ref(*k) if i is None else old.pop(i)[1]] = list(k)
        doc = next((x["doc"] for x in self.now.rows["kv"] if x["key"] == KEEP + MESSAGES_AT), None)
        if doc is not None and place:
            doc[""] = place

    def now_line(self, ref):
        return self.live._line(ref)

    def ref(self, p, n):
        """Of a line that comes in now: behind every line of `p` that the store has."""
        return self.now.ref(p, store_back.AFTER + self.first * store_back.ROOM + n)

    # --- the difference ----------------------------------------------------------------------------------------------------
    def _diff(self):
        self.insert, self.update, self.delete, self.close = {t: [] for t in TABLES}, [], [], []
        self.places = next((x["doc"] for x in self.now.rows["kv"] if x["key"] == KEEP + MESSAGES_AT), None) or {}
        gone = {(t, r["id"]) for t in ("tasks", "goals") for r in self.was.rows[t]} - {(t, r["id"]) for t in ("tasks", "goals") for r in self.now.rows[t]}
        for t in TABLES:
            if t in ("events", "notes", "findings"):
                continue
            was, seen = {_key(t, r): r for r in self.was.rows[t]}, set()
            for r in self.now.rows[t]:
                k = _key(t, r)
                seen.add(k)
                o = was.get(k)
                cols = [c for c in r if o is not None and r[c] != o[c] and c != "created" and not (c in LINKS and r[c] is None and (LINKS[c], o[c]) in gone)]
                if o is None:
                    self.insert[t].append(r)
                elif t == "messages":
                    if "doc" in cols:
                        self.why.update((p, SAME_ID) for p, ms in self.places.items() if p in self.take and r["id"] in (i for i, _n in ms))
                elif t in ("texts", "decisions"):
                    if {"sha256", "locked", "doc"} & set(cols):
                        self.insert[t].append(r)
                elif cols:
                    self.update.append((t, k, r, o, cols))
            self._gone(t, [r for k, r in was.items() if k not in seen])
        self._lines()
        self._questions()
        self._findings()

    def _gone(self, t, rows):
        for r in rows:
            owner = r.get("id") if t == "tasks" else r.get("task_id")
            if t in STAY or t in ("tasks", "decisions") and owner in self.hidden:
                continue
            if t in ("kv", "cursors", "merge_queue"):
                if t == "kv" and r["key"].startswith((KEEP + "jobs/", KEEP + "logs/")):
                    continue
                self.delete.append((t, _key(t, r)))
                continue
            p = FILE[t].format(**r)
            if p not in self.stays:
                self.why.setdefault(p, "an entry of it is gone")

    def _lines(self):
        for t in ("events", "notes"):
            for r in self.now.rows[t]:
                at = self.live._line(r["ref"])
                if at and at[1] in self.fresh.get(at[0], ()):
                    self.insert[t].append(dict(r, ref=self.ref(*at), **({"body": self.lead[at] + r["body"]} if t == "notes" and at in self.lead else {})))
        new = {store_load_more.store_messages.REF + m["id"] for m in self.insert["messages"]}
        self.insert["events"] = [e for e in self.now.rows["events"] if e["ref"] in new] + self.insert["events"]
        for p, n, body in self.more:
            row = next(r for r in self.now.rows["notes"] if self.live._line(r["ref"]) == (p, n))
            self.insert["notes"].insert(0, dict(row, body=body, ref=self.ref(p, n), at=self.now.at(p)))

    def _questions(self):
        was, now = ({e["ref"]: e for e in l.rows["events"] if e["ref"].startswith(tuple(CLOSE))} for l in (self.was, self.now))
        for ref, e in was.items():
            if ref not in now or now[ref]["text"] != e["text"]:
                col, kind = CLOSE[ref.partition("ask:")[0] + "ask:"]
                self.close.append((col, e[col], kind, store_plans.ask_start(ref)))
        self.insert["events"] += [dict(e, ref=f"{ref}:{self.first}") for ref, e in now.items() if ref not in was or was[ref]["text"] != e["text"]]

    def _findings(self):
        """Their files stay files and are not in `imports`: a review the store does not know, or one of a task that changed."""
        new = {r["id"] for r in self.insert["tasks"]} | {k[0] for t, k, *_ in self.update if t == "tasks"}
        for p, f in self.ls.files.items():
            if f.kind == "findings" and p.split("/")[1] in new:
                store_load_more.load_findings(self.now, self.ls.root, p)
        have = {_key("findings", r): r for r in self.live.rows["findings"]}
        for r in self.now.rows["findings"]:
            o = have.get(_key("findings", r))
            if o is None:
                self.insert["findings"].append(r)
            elif cols := [c for c in ("state", "title", "severity", "doc") if o[c] != r[c]]:
                self.update.append(("findings", _key("findings", r), r, o, cols))

    # --- the report --------------------------------------------------------------------------------------------------------
    def stop(self):
        """Stop: a file whose change nobody may decide but a person."""
        if self.why:
            some, show = sorted(self.why.items()), store_files.show
            hint = "`--keep PATH` keeps what the store has, and the file as it is stays readable in the dated copy of that import (before-store-...)" + (
                "; `--take PATH` adds the file's lines to what the store has" if LINE in self.why.values() else "")
            raise Stop(f"nothing was imported: {len(some)} file(s) changed in a way that nobody decides but you: " + ", ".join(f"{show(p)} ({x})" for p, x in some[:20]) +
                       (f" and {len(some) - 20} more" if len(some) > 20 else "") + f". {hint}")

    def report(self):
        n = {t: len(rows) for t, rows in self.insert.items() if rows}
        out = [f"{len(self.changed)} file(s) changed while the store was off" + (": " if self.changed else "") + ", ".join(map(store_files.show, self.changed[:20])) +
               (f" and {len(self.changed) - 20} more" if len(self.changed) > 20 else "")]
        out.append("new rows: " + (", ".join(f"{t} {k}" for t, k in n.items()) or "none") + f"; changed: {len(self.update)}; taken away: {len(self.delete)}; hidden tasks: {len(self.hidden)}")
        out += [f"kept as the store has it: {store_files.show(p)}" for p in sorted(self.keep)]
        return out + [f"added to what the store has: {store_files.show(p)}" for p in sorted(self.take)]


# --- the write -----------------------------------------------------------------------------------------------------------
class _Rows:
    def __init__(self, rows):
        self.rows = rows


def _set(tx, t, r, cols, more=""):
    where = " AND ".join(f"t.{c} = n.{c}" for c in KEYS[t])
    with store_load.quietly(t):
        n = tx.run(f"UPDATE {t} t SET {', '.join(f'{c} = n.{c}' for c in cols)}{more} FROM json_populate_record(NULL::{t}, %(r)s::json) n WHERE {where}",
                   {"r": json.dumps(r, default=lambda v: v.isoformat(), ensure_ascii=False)})
    if n != 1:
        raise Stop(f"nothing was imported: the store has {n} rows for one of {t}")


def _update(tx, t, k, r, o, cols):
    """`doc`: what the file's document had and has not any more goes, what the store keeps beside it stays."""
    r = dict(r)
    if "doc" in cols and o is not None and isinstance(r["doc"], dict) and isinstance(o["doc"], dict):
        got = tx.one(f"SELECT doc FROM {t} WHERE " + " AND ".join(f"{c} = %({c})s" for c in KEYS[t]) + " FOR UPDATE", dict(zip(KEYS[t], k)))
        if got and isinstance(got["doc"], dict):
            r["doc"] = dict({x: v for x, v in got["doc"].items() if x not in o["doc"]}, **r["doc"])
    _set(tx, t, r, cols, ", version = t.version + 1" if t in store.VERSIONED or t == "kv" else "")


def apply(tx, p):
    """The rows of the plan `p`, in an order the keys and links allow."""
    for col, ident, kind, start in p.close:
        tx.run(f"UPDATE events SET closed_at = now(), closed_by = %(a)s WHERE {col} = %(i)s AND kind = %(k)s AND closed_at IS NULL "
               "AND (%(s)s = '' OR starts_with(ref, %(s)s))", {"a": store_load.ACTOR, "i": ident, "k": kind, "s": start})
    for tid in sorted(p.hidden):
        tx.run("UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten', version = version + 1, updated = now() WHERE id = %(i)s AND hidden_at IS NULL", {"i": tid})
    new = {t: {r["id"] for r in p.insert[t]} for t in ("tasks", "goals")}
    late = [u for u in p.update if u[0] == "cursors" or any(u[2].get(c) in new[t] for c, t in LINKS.items() if c in u[4])]
    for u in p.update:
        if u not in late:
            _update(tx, *u)
    rows, places = dict(p.insert), p.insert["cursors"]
    rows["cursors"] = []
    for t in UPSERT:
        for r in rows[t]:
            if tx.one(f"SELECT 1 FROM {t} WHERE {KEYS[t][0]} = %(k)s", {"k": r[KEYS[t][0]]}):
                _update(tx, t, _key(t, r), r, None, [c for c in r if c not in KEYS[t]])
                rows[t] = [x for x in rows[t] if x is not r]
    if rows["texts"]:
        revs = {(x["owner"], x["name"]): x["rev"] for x in tx.all("SELECT owner, name, max(rev) AS rev FROM texts WHERE owner = ANY(%(o)s) GROUP BY owner, name",
                                                                   {"o": [r["owner"] for r in rows["texts"]]})}
        rows["texts"] = [dict(r, rev=revs.get((r["owner"], r["name"]), 0) + 1) for r in rows["texts"]]
    clash = store_import.clashes(tx, _Rows(rows))
    if clash:
        raise Stop(f"nothing was imported, the store has {len(clash)} of these already: " + ", ".join(list(dict.fromkeys(clash))[:20]))
    store_import.insert(tx, _Rows(rows))
    for t, k, r, o, cols in late:
        if t != "cursors":
            _update(tx, t, k, r, o, cols)
    _cursors(tx, places + [u[2] for u in late if u[0] == "cursors"])
    for t, k in p.delete:
        tx.run(f"DELETE FROM {t} WHERE " + " AND ".join(f"{c} = %({c})s" for c in KEYS[t]), dict(zip(KEYS[t], k)))


def _cursors(tx, rows):
    """A reader's place in the messages is that of the last one it has read."""
    refs = [r["last_id"] for r in rows if r["last_tx"] == store_load_more.IMPORT]
    at = {x["ref"]: x for x in tx.all("SELECT ref, id, tx::text AS tx FROM events WHERE ref = ANY(%(r)s)", {"r": refs})} if refs else {}
    for r in rows:
        if r["last_tx"] == store_load_more.IMPORT:
            r = dict(r, last_tx=at[r["last_id"]]["tx"], last_id=at[r["last_id"]]["id"])
        tx.run("INSERT INTO cursors (reader, last_tx, last_id, doc, at) VALUES (%(reader)s, %(last_tx)s::xid8, %(last_id)s, %(doc)s, %(at)s) ON CONFLICT (reader) "
               "DO UPDATE SET last_tx = excluded.last_tx, last_id = excluded.last_id, doc = excluded.doc, at = excluded.at", r)


def _note(tx, p, copy):
    """The files' new hashes; the choices; that the store is the truth again."""
    rows = []
    for x in p.changed:
        f, had = p.disk.get(x), p.had.get(x)
        target = store_back.KEPT if x in p.keep else store_back.GONE if f is None else f.kind
        rows.append({"path": x, "rev": had["rev"] + 1 if had else 1, "sha256": f.sha if f else "", "bytes": f.bytes if f else 0, "rows": p.now.n.get(x, 0) if f else 0,
                     "target": target})
    store_import.note(tx, rows)
    for x in sorted(p.take | p.keep):
        word = "--keep: the store's rows stay" if x in p.keep else "--take: its new lines were added to the store's"
        f, had = p.disk.get(x), p.had.get(x)
        was, now = (had["sha256"] if had else "") or "no file", f.sha if f else "no file"
        tx.event("decision", "orchestrator", f"store import {word}: {store_files.show(x)[:200]}. sha256 the store gave: {was}, of the file: {now}, in {copy}/", trust="orchestrator", level="warn",
                 ref=f"again:choice:{p.first}:{hashlib.sha256(x.encode('utf-8', 'backslashreplace')).hexdigest()[:16]}")
    tx.event("system", "ccbridge", f"store import: {len(p.changed)} file(s) that changed while the store was off were taken in", ref=f"again:home:{p.first}")


def prove(tx, p):
    """The old layout the store gives now is the files again, but for what a person decided (`--take`, `--keep`)."""
    live = store_back.Live(store_back.rows(tx), store_back.imports(tx), p.now.private)
    listed = json.loads(p.read("repos.json"))["repos"] if "repos.json" in p.disk else {}
    live.files["repos.json"] = {"repos": {k: {x: y for x, y in r.items() if x != "import" or k not in listed}       # `store off` lists those an import had to add
                                          for k, r in live.files.get("repos.json", {"repos": {}})["repos"].items()}}
    apart = p.take | p.stays
    if not live.same_reads or READS not in p.changed:           # its marks are inodes: `store off` wrote others than the import kept
        apart = apart | {READS}
    apart = apart | {x for x in live.files if x.startswith("logs/") and x.endswith("/repo.json") and x not in p.disk}       # made again beside the store's own lines
    files = {x: f for x, f in p.disk.items() if x not in apart}
    bad = [x for x in store_export.compare(files, p.read, live)[1] if x.replace(" (nobody had it)", "") not in apart]
    if bad:
        raise Stop(f"nothing was imported: {len(bad)} file(s) would not come back from the store as they are: " + ", ".join(map(store_files.show, bad[:20])))


def take_in(h, root, say, leave=(), take=(), keep=()):
    """Between the marker and the switch: one transaction, or nothing."""
    ls, copy = store_import.copied(h, root, leave)
    store_import.step(h, "load")
    read = store_files.reader(copy, ls.files)
    with store.Writer(store_load.ACTOR).transaction() as tx:
        store_import.alone(tx)
        p = Plan(tx, ls, read, take, keep)
        p.stop()
        apply(tx, p)
        _note(tx, p, os.path.basename(copy))
        store_import.step(h, "prove")
        prove(tx, p)
        store_import.step(h, "look again")
        store_import.look_again(ls, root, leave)
        store_import.step(h, "commit")
    store_import.step(h, "saved")
    for line in p.report():
        say(line)
    say(f"copy of the files: {copy}")


def dry_run(root, say, leave=(), take=(), keep=()):
    ls = store_files.listing(root, leave)
    store_files.check(ls)
    with store.reader() as r:
        p = Plan(r, ls, store_files.reader(root, ls.files, {}), take, keep)
    p.stop()
    for line in p.report():
        say(line)
    say("dry run: nothing was changed")
    return 0
