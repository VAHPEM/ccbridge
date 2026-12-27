# -*- coding: utf-8 -*-
"""Goals, REQs, ideas, their texts and background runs in the store (docs/design/STORE.md 1.4, 2; step 7a): what `eureka_store` does when
config `store` is "on". Only `eureka_store`, `reqbg_proc` and `store_people` call this; everybody else goes on using `eureka_store`'s functions.

- **A change** (`update`) locks the row, runs the caller's checks on the document read under that lock, writes it and its event with the
  person in one transaction (`store_tasks.transaction`); what the caller writes in it (`put_text`, `note`) joins. A refusal undoes all of it.
- **Numbers** come from the rows `goal`, `req`, `idea` of `counters` (`next`: the next one given), never below a row or a folder there is.
  `reqs_lock` holds the row `req`: the look for a REQ's key and its creation are one. Order of locks: tasks, counters, goals, REQs, ideas.
- **Texts** have their file's name under the goal's or REQ's folder (`brief.md`, `rule.json`, `handoffs/1.md`); a change is a new revision, a
  lock a last one with `locked`: the database takes none after it.
- **Background runs**: the REQ's row is the lock of all its runs. No process is asked or started in here: `orch_reqbg` does it in between.
- **Whose repository**: `reqs.repo`, and the key `repo_key` in the document of a goal or idea (never given out); a rename changes neither,
  a clone that joins or leaves a repository takes along what was recorded for its folder (`moved`). Lists leave out another person's private repositories, a read by id does not, a change there is refused.
- **Reads**: the versions of all rows of a kind are one question, a document is sent again only when its version changed; in a round
  (`watch_round`) that look holds for `store_tasks.LOOK` seconds or until this thread writes."""
import contextlib
import hashlib
import json
import os
import re
import secrets
import time

from . import jobs, orch_base, orch_ident, repoaddr, store, store_door_client, store_door_rights, store_people, store_tasks, watch_round
from .orch_base import OrchestratorError
from .store_spool import clean

TABLES = {"goal": "goals", "req": "reqs", "idea": "ideas"}
PREFIX = {"goal": "G", "req": "REQ", "idea": "I"}
KEY = "repo_key"                                        # doc key of a goal's or idea's repository; never in what is read
BOOK = "observations"
ROLES = {"factory": "orchestrator", "eureka": "eureka", "ccbridge": "ccbridge"}      # an actor of `eureka_store` -> events.from_role
_WHOSE = {"goal": f"goals.doc ->> '{KEY}'", "req": "reqs.repo", "idea": f"ideas.doc ->> '{KEY}'"}       # with its table: `repos` has a `doc` too


@contextlib.contextmanager
def transaction():
    with store_tasks.transaction() as tx:
        _forget()
        yield tx


def _forget():
    (watch_round.kept() or {}).pop("eureka", None)


# --- reading -----------------------------------------------------------------------------------------------------------
def versions(kind):
    """{id: (version, hidden)} of all rows of `kind` ("bg": of all background runs)."""
    if kind == "bg":
        got = store_tasks.rows("SELECT req_id || '/' || name AS id, updated::text AS version, false AS hidden FROM bg_runs")
    else:
        got = store_tasks.rows(f"SELECT id, version, NOT ({store_people.sees_sql(_WHOSE[kind])}) AS hidden FROM {TABLES[kind]}", {"person": store_people.viewer()})
    return {r["id"]: (r["version"], r["hidden"]) for r in got}


def documents(kind, ids):
    """[{id, version, doc}] of these rows of `kind`."""
    if kind == "bg":
        return store_tasks.rows("SELECT req_id || '/' || name AS id, updated::text AS version, doc::text AS doc FROM bg_runs "
                                "WHERE req_id || '/' || name = ANY(%(ids)s)", {"ids": ids})
    return store_tasks.rows(f"SELECT id, version, (doc - '{KEY}')::text AS doc FROM {TABLES[kind]} WHERE id = ANY(%(ids)s)", {"ids": ids})


def _look(kind):
    """{id: (the document's text, hidden)} of all rows of `kind`: one question, and one more when some changed."""
    kept, inside = watch_round.kept(), store_tasks._now.tx is not None
    if kept is not None and not inside:
        have = kept.setdefault("eureka", {}).get(kind)
        if have and watch_round.holds(have[0], store_tasks.LOOK):
            return have[1]
    now, base = time.monotonic(), store_tasks._base()
    seen, docs = versions(kind), store_tasks._docs
    key = (lambda i: (*base, f"{kind}:{i}"))
    out = {}
    if not inside:                          # rolled back, a version number is used again: nothing is kept from inside
        for i, (v, hidden) in seen.items():
            hit = docs.get(key(i))
            if hit is not None and hit[0] == v:
                out[i] = (hit[1], hidden)
    left = [i for i in seen if i not in out]
    for r in documents(kind, left) if left else ():
        out[r["id"]] = (r["doc"], seen[r["id"]][1])
        if not inside:
            docs[key(r["id"])] = (r["version"], r["doc"])
    if kept is not None and not inside:
        kept["eureka"][kind] = (now, out)
    return out


def _round():
    return watch_round.kept() is not None and store_tasks._now.tx is None


def read(kind, ident):
    """The document, an object of the caller's own; None without a row."""
    if _round():
        hit = _look(kind).get(ident)
        if hit is not None:                 # one made since that look: asked below
            return json.loads(hit[0])
    got = documents(kind, [ident])
    return json.loads(got[0]["doc"]) if got else None


def exists(kind, ident):
    return _round() and ident in _look(kind) or there(kind, ident)


def there(kind, ident):
    return bool(store_tasks.rows(f"SELECT 1 AS x FROM {TABLES[kind]} WHERE id = %(id)s", {"id": ident}))


def docs(kind):
    """The documents of the list of `kind`, by number; an imported one may be called `G-1-mac` (`store_foreign`)."""
    got = _look(kind)
    return [json.loads(got[i][0]) for i in sorted(got, key=lambda i: (int((re.search(r"\d+", i) or "0")[0]), i)) if not got[i][1]]


def stamps(ids):
    """The versions of these REQs, None for one that is not there."""
    got = {r["id"]: r["version"] for r in store_tasks.rows("SELECT id, version FROM reqs WHERE id = ANY(%(ids)s)", {"ids": list(ids)})} if ids else {}
    return tuple(got.get(i) for i in ids)


# --- numbers and creation ----------------------------------------------------------------------------------------------
def _counter(tx, kind):
    with store_door_rights.core(tx):
        tx.run("INSERT INTO counters (name, next) VALUES (%(n)s, 1) ON CONFLICT DO NOTHING", {"n": kind})
        return tx.one("SELECT next FROM counters WHERE name = %(n)s FOR UPDATE", {"n": kind})["next"]


def next_id(kind, floor):
    """-> "REQ-<n>". `floor`: the highest number of a folder there is."""
    with transaction() as tx:
        n = _counter(tx, kind)
        top = tx.one(f"SELECT coalesce(max(substring(id FROM '[0-9]+$')::int), 0) AS n FROM {TABLES[kind]}")["n"]
        n = max(n, top + 1)
        if store_door_rights.acting() and not (isinstance(floor, int) and floor <= n):
            raise store.StoreError(f"refused: the store counts to {PREFIX[kind]}-{n}, a folder says {PREFIX[kind]}-{floor}: move that folder away; nothing was changed")
        n = max(n, floor + 1)
        with store_door_rights.core(tx):
            tx.run("UPDATE counters SET next = %(v)s WHERE name = %(n)s", {"v": n + 1, "n": kind})
    return f"{PREFIX[kind]}-{n}"


@contextlib.contextmanager
def reqs_lock():
    with transaction() as tx:
        _counter(tx, "req")
        yield


def find_by_key(key):
    """The REQ (not canceled) with this key, None without one."""
    got = store_tasks.rows("SELECT id, repo, doc::text AS doc FROM reqs WHERE key = %(k)s AND state <> 'canceled'", {"k": key})
    if not got:
        return None
    _mine(got[0]["id"], got[0]["repo"])
    return json.loads(got[0]["doc"])


def _mine(ident, repo):
    if repo is not None and not store_tasks.rows(f"SELECT {store_people.sees_sql('%(repo)s')} AS yes", {"repo": repo, "person": store_people.viewer()})[0]["yes"]:
        raise store.StoreError(f"{ident} is in a private repository of somebody else: nothing was changed")


def _cols(kind, d):
    text = (lambda k: d[k] if isinstance(d.get(k), str) and d[k] else None)
    if kind == "idea":
        return {"state": text("state") or "parked", "title": store_tasks.line(text("text") or "", 200)}
    c = {"state": text("state") or ("drafting" if kind == "goal" else "submitted"), "title": text("title") or ""}
    return c if kind == "goal" else dict(c, goal_id=text("goal"), key=text("key"), owner=text("owner"))


def _value(k):
    return "(SELECT id FROM goals WHERE id = %(goal_id)s)" if k == "goal_id" else f"%({k})s"


def create(kind, doc, by="factory"):
    """The row of a new goal, REQ or idea, and its event."""
    d = clean(doc)
    store_door_rights.owner(None, None, None, d.get("owner"))
    with transaction() as tx:
        repo = store_tasks._repo(tx, d.get("repo"))
        _mine(d["id"], repo)
        c = dict(_cols(kind, d), id=d["id"], person=store_people.viewer())
        c["doc"] = d if kind == "req" else dict(d, **{KEY: repo})
        if kind == "req":
            c["repo"] = repo
        tx.run(f"INSERT INTO {TABLES[kind]} ({', '.join(c)}, created, updated) VALUES ({', '.join(map(_value, c))}, now(), now())", c)
        _event(tx, kind, dict(id=d["id"], title=c["title"], repo=repo), "created", f"{kind if kind != 'req' else 'REQ'} created: {c['title']}", by)
    return doc


# --- changes -----------------------------------------------------------------------------------------------------------
def _event(tx, kind, row, what, text, by=None, **more):
    """An event about a goal, REQ or idea. Its number stands in front, for a goal or idea has no column of its own."""
    tx.event(what, ROLES.get(by) or ("ve" if tx._actor == store_people.viewer() else "orchestrator"), store_tasks.line(f"{row['id']} {text}"),
             req_id=row["id"] if kind == "req" else None, repo=row["repo"], person=store_people.viewer(), **more)


def _locked(tx, kind, ident):
    row = tx.one(f"SELECT id, state, title, person, {_WHOSE[kind]} AS repo, (doc - '{KEY}')::text AS doc FROM {TABLES[kind]} WHERE id = %(id)s "
                 "FOR NO KEY UPDATE", {"id": ident})
    if row is None:
        raise LookupError(f"no {ident}")
    _mine(ident, row["repo"])
    store_door_rights.rows([row], tx, change=True)
    return row


def update(kind, ident, change, stamp=False):
    """Read, change, write under the row's lock. `change(d)` may raise to refuse: nothing is written. `stamp`: `updated` is set."""
    with transaction() as tx:
        row = _locked(tx, kind, ident)
        old, d = json.loads(row["doc"]), json.loads(row["doc"])
        change(d)
        if stamp:
            d["updated"] = jobs.now_iso()
        new = clean(d)
        store_door_rights.owner(tx, row, old.get("owner"), new.get("owner"))
        was, now = _cols(kind, old), _cols(kind, new)
        sets = {k: v for k, v in now.items() if v != was[k]}
        named = "".join(f"{k} = {_value(k)}, " for k in sets)
        tx.run(f"UPDATE {TABLES[kind]} SET {named}doc = %(doc)s, version = version + 1, updated = now() WHERE id = %(id)s",
               dict(sets, id=ident, doc=new if kind == "req" else dict(new, **{KEY: row["repo"]})))
        _said(tx, kind, row, old, new, was["state"], now["state"])
    return new


def _said(tx, kind, row, old, new, was, now):
    """The event of a change: an open question, its answer, a new state, a background run's change, or which fields changed."""
    past, hist = len(old.get("history") or []), new.get("history") or []
    last = hist[-1] if len(hist) > past and isinstance(hist[-1], dict) else {}
    by, title = last.get("actor"), new.get("title") or row["title"]
    if kind == "req" and was != now and now == "input_required":
        asked = (new.get("input") or [{}])[-1].get("question")
        _event(tx, kind, row, "question", f"{title}: {asked}", by, to_role="orchestrator", trust="worker", ref="req-ask:" + secrets.token_hex(16))
    elif was != now:
        asked = kind == "req" and was == "input_required" and tx.one(
            "UPDATE events SET closed_at = now(), closed_by = %(by)s WHERE req_id = %(id)s AND kind = 'question' AND closed_at IS NULL RETURNING ref",
            {"by": tx._actor, "id": row["id"]})
        if asked and now == "working":
            _event(tx, kind, row, "answer", f"{title}: answered", by, to_role="eureka", reply_to=asked["ref"])
        else:
            _event(tx, kind, row, "state", f"{title}: {was} -> {now}", by)
    elif last.get("bg"):
        _event(tx, kind, row, "system", f"{title}: background run {last.get('run')}: {last['bg']}", by)
    else:
        keys = sorted(k for k in {*new, *old} - {"updated"} if new.get(k) != old.get(k) or (k in new) != (k in old))
        if keys:
            _event(tx, kind, row, "system", f"{title}: {', '.join(keys)} changed", by)


# --- texts and observations --------------------------------------------------------------------------------------------
def _newest(owner, name):
    got = store_tasks.rows("SELECT rev, body, locked FROM texts WHERE owner = %(o)s AND name = %(n)s ORDER BY rev DESC LIMIT 1", {"o": owner, "n": name})
    return got[0] if got else None


def text(owner, name):
    """The newest revision, None without one."""
    got = _newest(owner, name)
    return got["body"] if got else None


def texts(owners):
    """{(owner, name): body} of all texts of these goals or REQs, in one question."""
    return {(r["owner"], r["name"]): r["body"] for r in store_tasks.rows(
        "SELECT DISTINCT ON (owner, name) owner, name, body FROM texts WHERE owner = ANY(%(o)s) ORDER BY owner, name, rev DESC", {"o": list(owners)})}


def names(owner):
    """The names of its texts, and `observations.jsonl` when there is an observation."""
    return [r["name"] for r in store_tasks.rows("SELECT DISTINCT name FROM texts WHERE owner = %(o)s UNION SELECT 'observations.jsonl' FROM notes "
                                                "WHERE owner = %(o)s AND book = %(b)s ORDER BY name", {"o": owner, "b": BOOK})]


def put_text(owner, name, body, locked=False, add=False):
    """A new revision, `locked`: the last one; `add`: `body` comes after what is there. Refused when the newest one is locked."""
    body = clean(body)
    with transaction() as tx:
        kind = "goal" if owner.startswith("G-") else "req"
        row, last = _locked(tx, kind, owner), _newest(owner, name) or {"rev": 0, "body": "", "locked": False}
        if last["locked"]:
            raise OrchestratorError(f"refused: {name} of {owner} is locked")
        whole = last["body"] + body if add else body
        tx.run("INSERT INTO texts (owner, name, rev, body, sha256, locked, actor, at) VALUES (%(o)s, %(n)s, %(r)s, %(b)s, %(s)s, %(l)s, %(a)s, now())",
               {"o": owner, "n": name, "r": last["rev"] + 1, "b": whole, "l": locked, "a": tx._actor,
                "s": hashlib.sha256(whole.encode("utf-8")).hexdigest()})
        _event(tx, kind, row, "system", f"{row['title']}: {name} {'locked' if locked else 'added to' if add else 'written'}")


def note(rid, line):
    """One observation, a JSON line."""
    with transaction() as tx:
        row = _locked(tx, "req", rid)
        tx.run("INSERT INTO notes (owner, book, at, actor, body) VALUES (%(o)s, %(k)s, now(), %(a)s, %(b)s)",
               {"o": rid, "k": BOOK, "a": tx._actor, "b": clean(line)})
        _event(tx, "req", row, "system", f"{row['title']}: an observation")


def notes(rids, most=None):
    """{REQ id: [its observations' lines, oldest first]}, of each the newest `most`, in one question."""
    out = {}
    for r in store_tasks.rows("SELECT owner, body FROM (SELECT id, owner, body, row_number() OVER (PARTITION BY owner ORDER BY id DESC) AS n FROM notes "
                              "WHERE book = %(b)s AND owner = ANY(%(o)s)) x WHERE %(m)s::int IS NULL OR n <= %(m)s ORDER BY id",
                              {"b": BOOK, "o": list(rids), "m": most}):
        out.setdefault(r["owner"], []).append(r["body"])
    return out


# --- background runs ---------------------------------------------------------------------------------------------------
def as_wrapper():
    """For `reqbg_proc.main`, ccbridge's own process above a run and outside its sandbox: it writes how the run ended, though it is what
    `refuse_inside_worker` knows a run by. The run itself, and whatever it starts, stays refused: another process, marked and confined."""
    from . import reqbg_proc
    if os.environ.get(orch_base.REQBG_VAR) or reqbg_proc.confined():
        raise OrchestratorError("refused: this process runs under a REQ background run")
    store_tasks._passed["as"] = (os.getpid(), *(os.environ.get(k) for k in (*orch_ident._WORKER_VARS, orch_base.REQBG_VAR)))


def runs(rid):
    """{name: record} of one REQ's background runs."""
    if _round():
        return {i.partition("/")[2]: json.loads(t) for i, (t, _) in sorted(_look("bg").items()) if i.partition("/")[0] == rid}
    return bg_runs(rid)


def bg_runs(rid):
    """`runs`, asked now."""
    return {r["name"]: json.loads(r["doc"]) for r in
            store_tasks.rows("SELECT name, doc::text AS doc FROM bg_runs WHERE req_id = %(r)s ORDER BY name", {"r": rid})}


def update_runs(rid, change):
    """`change(runs)` edits {name: record}, under the lock of the REQ's row. -> what it returned."""
    with transaction() as tx:
        row = _locked(tx, "req", rid)
        old, new = bg_runs(rid), bg_runs(rid)
        out = change(new)
        for name, rec in new.items():
            if rec == old.get(name):
                continue
            rec, was = clean(rec), (old.get(name) or {}).get("state")
            pid = rec.get("pid")
            tx.run("INSERT INTO bg_runs (req_id, name, state, host, pid, person, doc, updated) VALUES (%(r)s, %(n)s, %(s)s, %(h)s, %(p)s, %(w)s, %(d)s, "
                   "clock_timestamp()) ON CONFLICT (req_id, name) DO UPDATE SET state = excluded.state, host = excluded.host, pid = excluded.pid, "
                   "doc = excluded.doc, updated = excluded.updated",
                   {"r": rid, "n": name, "s": str(rec.get("state")), "h": store.host(), "p": pid if isinstance(pid, int) else None, "w": store_people.viewer(), "d": rec})
            if rec.get("state") != was:
                _event(tx, "req", row, "system", f"{row['title']}: background run {name}: {was or 'new'} -> {rec.get('state')}", "ccbridge")
    return out


# --- a clone that joins or leaves a repository (`store_repos.change`, in its transaction) --------------------------------
def moved(tx, path, was, now, every):
    """The goals, REQs and ideas of the folder `path` go from the repository `was` to `now`, `every`: all of `was`."""
    for kind, table in TABLES.items():
        ids = [r["id"] for r in tx.all(f"SELECT id, doc ->> 'repo' AS repo FROM {table} WHERE {_WHOSE[kind]} = %(was)s ORDER BY id FOR UPDATE",
                                       {"was": was}) if every or (r["repo"] and repoaddr.top(r["repo"]) == path)]
        if ids:
            sets = "repo = %(now)s" if kind == "req" else f"doc = jsonb_set(doc, '{{{KEY}}}', to_jsonb(%(now)s::text))"
            tx.run(f"UPDATE {table} SET {sets}, version = version + 1 WHERE id = ANY(%(ids)s)", {"now": now, "ids": ids})


store_door_client.wrap(globals())
