# -*- coding: utf-8 -*-
"""People in the store (docs/design/STORE.md 2, 2.2 and 3.2): whose a plan, a task, a job and a repository is, who sees it, who may
change or start it, each one's worker slots, the claim of a queued job and a plan that changes hands.

There is one person until somebody adds a second: `people` has the row `ve`, the columns `person` default to it, and nothing here has
to be called for that one to work. Every function takes an open transaction `tx` (`store.writer(...).transaction()`, for `people`,
`me`, `sees` and the two `check_*` a reader's too), so the caller writes its own rows and events in the same one; a refusal is a
`StoreError` and rolls all of it back. `person`, `by` and `to` are ids of `people`.
There is one administrator (3.2); private repositories stay unused for now, and are order, not secrecy."""
import hashlib
import json
import os
import pwd

from . import config, corehome, orch_base, orch_ident, repoid, store, store_door_client, store_door_rights, store_repos

# take a queued job, if a slot of its person's share or an idle one is free and each thing it wants has room for the amount (2.2)
CLAIM = r"""
SELECT pg_advisory_xact_lock(hashtextextended('slots', 0));
INSERT INTO resources (name, capacity) SELECT DISTINCT w, 1 FROM jobs, unnest(wants) w WHERE id = %(id)s AND state = 'queued'
   AND NOT EXISTS (SELECT 1 FROM resources WHERE grp = w) ON CONFLICT DO NOTHING;
WITH want AS (SELECT j.id, w.name, sum(coalesce(w.amount, 1)) AS amount FROM jobs j, unnest(j.wants, j.amounts) AS w (name, amount)
     WHERE j.state = 'queued' GROUP BY 1, 2),
 rest AS (SELECT r.name, r.grp, r.capacity - coalesce((SELECT sum(h.amount) FROM holds h WHERE h.resource = r.name), 0)
                 - coalesce((%(keep)s::jsonb ->> r.name)::int, 0) AS n FROM resources r),       -- keep: what older waiting jobs need
 pick AS (SELECT DISTINCT ON (w.id, w.name) w.id, w.name, w.amount, r.name AS resource     -- of a group: the fullest one that still has room
            FROM want w JOIN rest r ON r.n >= w.amount AND (r.grp = w.name OR r.name = w.name AND NOT EXISTS (SELECT 1 FROM resources WHERE grp = w.name))
           ORDER BY w.id, w.name, r.n, r.name),
 free AS (SELECT * FROM jobs j WHERE state = 'queued'
     AND NOT EXISTS (SELECT 1 FROM want w LEFT JOIN pick p USING (id, name) WHERE w.id = j.id AND p.id IS NULL)
     AND NOT EXISTS (SELECT 1 FROM tasks t JOIN repos r ON t.repo IN (r.key, r.path) WHERE t.id = j.task_id AND r.person <> j.person)
     AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.id = j.task_id AND t.hidden_at IS NOT NULL)
     AND NOT EXISTS (SELECT 1 FROM people p WHERE p.id = j.person AND (p.state = 'paused' OR p.doc -> 'paused' IS NOT NULL))),
 share AS (
  SELECT p.id, p.slots, (SELECT count(*) FROM jobs j WHERE j.person = p.id AND j.state <> 'queued' AND j.ended IS NULL) AS used,
         (SELECT count(*) FROM free f WHERE f.person = p.id AND p.seen > now() - interval '1 minute') AS waiting FROM people p),
 room AS (SELECT sum(slots) - sum(used) AS n,
                 coalesce(sum(least(waiting, greatest(slots - used, 0))) FILTER (WHERE id <> %(person)s), 0) AS kept FROM share),
 next AS (
  SELECT j.id FROM jobs j JOIN share s ON s.id = j.person CROSS JOIN room r
   WHERE j.id = %(id)s AND j.person = %(person)s AND j.id IN (SELECT id FROM free)
     AND r.n > CASE WHEN s.used < s.slots THEN 0 ELSE r.kept END
     FOR UPDATE OF j SKIP LOCKED),
 held AS (INSERT INTO holds (resource, job_id, amount) SELECT p.resource, p.id, p.amount FROM pick p JOIN next USING (id))
UPDATE jobs SET state = 'starting', claimed = now(), version = version + 1 FROM next WHERE jobs.id = next.id RETURNING jobs.id;
"""
# a plan with its open tasks, their reviews and what is queued for them; what is over or runs stays (2)
GIVE = r"""
WITH mine AS (UPDATE tasks SET person = %(to)s, version = version + 1, updated = now()
               WHERE (id = %(plan)s OR plan_id = %(plan)s OR review_of IN (SELECT id FROM tasks WHERE plan_id = %(plan)s))
                 AND ended IS NULL AND person <> %(to)s RETURNING id)
UPDATE jobs SET person = %(to)s, version = version + 1 FROM mine WHERE jobs.task_id = mine.id AND jobs.state = 'queued';
"""


# --- who ---------------------------------------------------------------------------------------------------------------
def people(tx):
    """The rows of `people` [{"id", "name", "account", "state", "slots", "seen"}], the first one first. `state`: active, paused (`store_paused`) or left."""
    return tx.all("SELECT id, name, account, CASE WHEN state = 'active' AND doc -> 'paused' IS NOT NULL THEN 'paused' ELSE state END AS state, slots, seen "
                  "FROM people ORDER BY id <> 've', id")


def me(tx):
    """The id of the person this process works for (in the core: the door's caller): the only one there is, or the one whose Linux account runs it."""
    from . import store_door_runner
    return caller(tx, (orch_ident.acts_for() or (os.getuid(),))[0], store_door_runner._line.who is not None)


def caller(tx, uid, runner=False):
    """The id of the person whose Linux account `uid` is; the only one there is may have no account on record, then it is this process's. `store.Paused`
    for one who is paused; the `runner` of a job of theirs goes on."""
    active = [p for p in people(tx) if p["state"] != "left"]
    if len(active) == 1 and active[0]["account"] is None and uid == os.getuid():
        return active[0]["id"]
    try:
        login = pwd.getpwuid(uid).pw_name
    except KeyError:
        login = str(uid)
    for p in active:
        if p["account"] == login:
            if p["state"] == "paused" and not runner:
                from . import store_paused
                raise store.Paused(store_paused.text(p["id"]))
            return p["id"]
    raise store.StoreError(f"the Linux account {login} is no active person of this store: nothing was changed")


def viewer():
    """For whom this thread reads: whom a request is for (`webpeople.viewing`), the person of the transaction under way, else this process's
    (asked once in a round)."""
    from . import store_tasks, watch_round
    kept = watch_round.kept()
    if corehome.merges() and not orch_ident.acts_for():
        return store_tasks._now.who                 # None: of everybody
    if store_tasks._now.who or kept is None:
        return store_tasks._now.who or me(store_tasks._Rows())
    if "me" not in kept:
        kept["me"] = me(store_tasks._Rows())
    return kept["me"]


def whose():
    """`me`, asked by itself: `orch_ident.person`, once per process."""
    with store.reader() as r:
        return me(r)


def several():
    """Is there more than one person? One who is paused counts: their jobs may still run."""
    with store.reader() as r:
        return sum(p["state"] != "left" for p in people(r)) > 1


def person(tx, pid):
    """The row of an active person; StoreError names those there are."""
    rows = {p["id"]: p for p in people(tx) if p["state"] == "active"}
    if pid not in rows:
        raise store.StoreError(f"nobody here is {pid}; there is {', '.join(rows)}: nothing was changed")
    return rows[pid]


def authors(tx):
    """{person: {"name", "email"}} of all, also of one who left, that have a git name and an address on record."""
    return {p["id"]: {"name": p["git_name"], "email": p["git_mail"]}
            for p in tx.all("SELECT id, git_name, git_mail FROM people WHERE git_name <> '' AND git_mail <> ''")}


def set_author(tx, pid, name, email, by):
    """`authors`, one person's: both, or None and None. The event names no address."""
    person(tx, pid)
    tx.run("UPDATE people SET git_name = %(name)s, git_mail = %(mail)s, version = version + 1 WHERE id = %(id)s",
           {"id": pid, "name": name, "mail": email})
    _note(tx, by, f"the git name and address of {pid}'s commits were {'set' if name else 'cleared'}")


def take_authors(tx, had, write=True):
    """`ccbridge store import`: `had` (config `people`) into the empty columns of the people this store has. A filled one that says otherwise stays, and
    with it that person's other one: a commit never gets half of each. `write=False` only looks. -> lines for the report, without a name or an address"""
    if not had:
        return []
    rows = {p["id"]: (p["git_name"] or None, p["git_mail"] or None)
            for p in tx.all("SELECT id, git_name, git_mail FROM people ORDER BY id" + " FOR UPDATE" * write)}
    new, same, other, nobody = [], [], [], []
    for pid, a in sorted(had.items()):
        want, has = (a["name"], a["email"]), rows.get(pid)
        kind = nobody if has is None else same if has == want else new if all(h in (None, w) for h, w in zip(has, want)) else other
        kind.append(pid)
        if write and kind is new:
            tx.run("UPDATE people SET git_name = %(name)s, git_mail = %(mail)s, version = version + 1 WHERE id = %(id)s",
                   {"id": pid, "name": want[0], "mail": want[1]})
    if write and new:
        tx.event("system", "ccbridge", f"store import: the git name and address of commits were set for {', '.join(new)}"[:500], ref="import:people")
    out = [f"authors of commits, config people: {what}: {', '.join(ids)}" for what, ids in (("taken over", new), ("the store has the same", same)) if ids]
    how = "`ccbridge person {} --name NAME --email ADDRESS`"
    out += [f"authors of commits, config people: NOT taken over: {pid}, the store has another name or address and keeps it; to change it: {how.format(pid)}" for pid in other]
    return out + [f"authors of commits, config people: NOT taken over: {pid}, no person of this store; once there is one: {how.format(pid)}" for pid in nobody]


def authors_seen():
    """`take_authors` for a dry run: only looks, and asks no server when config `people` names nobody."""
    had = config.load()["people"]
    try:
        if had:
            with store.reader() as r:
                return take_authors(r, had, write=False)
    except store.StoreError:
        return [f"authors of commits, config people: {', '.join(sorted(had))}: the store could not be asked who of them it knows; the import says it"]
    return []


def old_authors(tx, had):
    """`ccbridge store export`: config `people` as the files have it: the store's word about everybody it knows, `had` about the others."""
    known = {p["id"] for p in people(tx)}
    return dict({pid: a for pid, a in had.items() if pid not in known}, **authors(tx))


def writer(what):
    """(a writer, the caller's id) for a command about `what`; refused in a worker and while the store is off."""
    if store._local.joined is None:             # as `store.writer`: the door has looked at its caller, not at the core
        orch_base.refuse_inside_worker()
    if not store.enabled():
        raise orch_base.OrchestratorError(f"the store is off (config store=off), {what} are kept only in it: nothing was changed")
    with store.reader() as r:
        who = me(r)
    return store.writer(_actor(who)), who


def _actor(who, asked=None):
    name = asked or orch_ident.identity()
    return who if orch_ident.is_unknown(name) else name


def _note(tx, by, text, **more):
    """The `decision` event of a change: worded here, by the person or by an orchestrator for him."""
    tx.event("decision", "ve" if tx._actor == by else "orchestrator", text[:500], person=by, **more)


# --- who sees and changes what -----------------------------------------------------------------------------------------
def sees_sql(column):
    """The condition for a list's WHERE: `column` (a `repo`) is no private repository of somebody else than %(person)s."""
    return f"NOT EXISTS (SELECT 1 FROM repos seen WHERE {column} IN (seen.key, seen.path) AND seen.person <> %(person)s)"


def bare_sql():
    """`store_jobs.bare` in one question: a row `ids` with the ids of other people's private repositories, then the jobs whose `repo_id` is none of them."""
    return ("SELECT true AS ids, coalesce(jsonb_agg(key), '[]')::text AS row FROM repos WHERE person <> %(person)s UNION ALL "
            "SELECT false, jsonb_build_array(j.person, extract(epoch FROM j.ended)::float8, j.doc->'cwd', j.doc->'beacon_run', j.result->'usage', "
            "j.doc->'repo_id', j.host = %(host)s)::text FROM jobs j WHERE j.ended >= to_timestamp(%(at)s) AND coalesce(j.doc->>'task', '') = '' "
            "AND " + sees_sql("j.doc->>'repo_id'"))


CLOSED = "(SELECT md5(coalesce(string_agg(key || chr(10) || path, chr(10) ORDER BY key COLLATE \"C\"), '')) FROM repos WHERE person <> %(person)s)"


def place(tx, person, rid):
    """(where, sight): where `rid`, the id of a task or plan or the folder's name of one's run, is for `person`: "shut" (in a private
    repository of somebody else), "away" (hidden), "seen" (on the lists) or "none" (no task is called so); `sight_of` the ids on their
    lists and the repositories `CLOSED` to them: jobs of no task may be in one of those."""
    r = tx.all(f"SELECT count(*) AS n, bool_and({sees_sql('tasks.repo')}) AS yes, bool_and(hidden_at IS NOT NULL) AS hidden, "
               f"(SELECT md5(coalesce(string_agg(id, ',' ORDER BY id COLLATE \"C\"), '')) FROM tasks WHERE hidden_at IS NULL AND {sees_sql('tasks.repo')}) || {CLOSED} AS sight "
               "FROM tasks WHERE id = %(id)s OR right(beacon_run, length(%(id)s) + 1) = '/' || %(id)s", {"id": rid, "person": person})[0]
    return "none" if not r["n"] else "shut" if not r["yes"] else "away" if r["hidden"] else "seen", r["sight"]


def sight_of(ids, closed):
    return hashlib.md5(",".join(sorted(ids)).encode("utf-8"), usedforsecurity=False).hexdigest() + closed


def owners_sql(*columns):
    """The same question for a look that many share: whose private repository one of `columns` names, as the text of a JSON list. A list
    shows a row when nobody but the person who looks is in it."""
    return ("(SELECT coalesce(json_agg(seen.person), '[]') FROM repos seen WHERE seen.person IS NOT NULL "
            f"AND ({' OR '.join(f'{c} IN (seen.key, seen.path)' for c in columns)}))::text")


def sees(tx, person, repo):
    """Whether `repo` (key or path) is on this person's lists: shared, his own, or not known to be anybody's."""
    return tx.one(f"SELECT {sees_sql('%(repo)s')} AS yes", {"repo": repo, "person": person})["yes"]


def _task(tx, task_id):
    row = tx.one("SELECT t.id, t.kind, t.repo, t.plan_id, t.person, t.ended, t.hidden_why, p.name FROM tasks t "
                 "JOIN people p ON p.id = t.person WHERE t.id = %(id)s", {"id": task_id})
    if row is None:
        raise LookupError(f"no task or plan {task_id} in the store")
    return row


def check_change(tx, person, task_id):
    """Refuse a change (answer, note, accept, merge ...) of a task or plan in another's private repository. In a shared one it
    still lets everybody: decided since is that only the owner may (3.2), step 10 changes it here. -> the task's row {"id", "kind",
    "repo", "plan_id", "person", "ended", "hidden_why", "name"}."""
    row = _task(tx, task_id)
    if row["repo"] is not None and not sees(tx, person, row["repo"]):
        raise store.StoreError(f"{task_id} is in a private repository of somebody else: nothing was changed")
    return row


def check_start(tx, person, task_id):
    """`check_change`, and the task is one's own (a job runs on the Claude plan of the task's person) and not hidden."""
    row = check_change(tx, person, task_id)
    if row["person"] != person:
        raise store.StoreError(f"{task_id} is {row['name']}'s: a job starts only for a plan of one's own, take the plan over first")
    if row["hidden_why"]:
        raise store.StoreError(f"{task_id} is hidden ({row['hidden_why']}): no job starts for it")
    return row


# --- worker slots and the claim ----------------------------------------------------------------------------------------
def claim(tx, job_id, person, keep=None):
    """Take a queued job for its person's runner: True, and it is `starting` with its holds. False: not now (no slot, no room for an
    amount, it is gone or somebody else's). `keep` {resource: amount}: the room that older waiting jobs need, not to be taken.
    `store.Duplicate`, or the error of `holds_fit`: somebody else was faster, also not now, and the transaction is lost: let it out."""
    return bool(tx.run(CLAIM, {"id": job_id, "person": person, "keep": json.dumps(keep or {})}))


def set_slots(tx, slots, by, had=None):
    """Set worker slots {person: number}, the others keep theirs. -> `people` as it is then. The total is their sum. `had` {person: number}: what the
    caller saw; StoreError when it is no longer so, looked at under the lock."""
    tx.run("SELECT pg_advisory_xact_lock(hashtextextended('slots', 0))")            # no claim counts half of it
    changed = 0
    for pid, n in slots.items():
        now = person(tx, pid)["slots"]
        if had is not None and now != had[pid]:
            raise store.StoreError("the worker slots changed since this page was drawn: nothing was changed")
        changed += tx.run("UPDATE people SET slots = %(n)s, version = version + 1 WHERE id = %(id)s AND slots <> %(n)s", {"id": pid, "n": n})
    rows = people(tx)
    if not sum(p["slots"] for p in rows):
        raise store.StoreError("with no slot at all nothing would ever start: nothing was changed")
    if changed:
        _note(tx, by, slots_text(rows))
    return rows


def slots_text(rows):
    active = [p for p in rows if p["state"] == "active"]
    return f"worker slots: {', '.join('%s %d' % (p['id'], p['slots']) for p in active)} (together {sum(p['slots'] for p in active)})"


def parse_slots(words):
    """["ve=12", "bo=12"] -> {"ve": 12, "bo": 12}."""
    out = {}
    for w in words:
        pid, eq, n = w.partition("=")
        if not (pid and eq and n.isascii() and n.isdigit() and int(n) <= 1000) or pid in out:
            raise orch_base.OrchestratorError(f"{w!r}: give each person once, as PERSON=NUMBER (0 to 1000), like ve=12")
        out[pid] = int(n)
    return out


# --- a plan changes hands ----------------------------------------------------------------------------------------------
def give(tx, plan, to, by):
    """Give a plan to `to`: its open tasks, their reviews and queued jobs go along, a running job ends under the old owner. `by` is
    the owner; `to` is still let through, until step 10 (3.2: nobody takes a plan). False: it is `to`'s already. The
    caller has looked for the worktree and the run."""
    tx.run("SELECT 1 FROM tasks WHERE id = %(id)s FOR UPDATE", {"id": plan})        # two at once take turns
    row, new = _task(tx, plan), person(tx, to)
    if row["kind"] != "plan" or row["ended"] is not None:
        raise store.StoreError(f"{plan} is {'over' if row['kind'] == 'plan' else 'no plan'}: only an open plan changes hands")
    if by not in (row["person"], to):
        raise store.StoreError(f"{plan} is {row['name']}'s: only its owner gives it away, or the one who gets it takes it")
    if row["person"] == to:
        return False
    shut = tx.one("SELECT r.name, p.name AS whose FROM tasks t JOIN repos r ON t.repo IN (r.key, r.path) JOIN people p ON p.id = r.person "
                  "WHERE (t.id = %(plan)s OR t.plan_id = %(plan)s) AND t.ended IS NULL AND t.hidden_at IS NULL AND r.person <> %(to)s LIMIT 1",
                  {"plan": plan, "to": to})
    if shut:
        raise store.StoreError(f"{shut['name']} is private to {shut['whose']}, who has to run ccbridge repo share {shut['name']} first: "
                               "nothing was changed")
    store_door_rights.gives(tx, plan)
    tx.run(GIVE, {"plan": plan, "to": to})
    _note(tx, by, f"plan {'taken over from ' + row['name'] if by == to else 'given to ' + new['name']}", repo=row["repo"], plan_id=plan)
    return True


# --- repositories ------------------------------------------------------------------------------------------------------
def _repo(tx, path, lock="FOR UPDATE"):
    """The locked row of the repository in the folder `path` (its real path), or None: the store has not met it, so it is shared."""
    key = store_repos.find(tx, path)
    return key and tx.one(f"SELECT key, path, name, person, doc FROM repos WHERE key = %(key)s {lock}", {"key": key})


def _set_repo(tx, row, person, by, text):
    tx.run("UPDATE repos SET person = %(person)s WHERE key = %(key)s", {"person": person, "key": row["key"]})
    _note(tx, by, f"{row['name']}: {text}", repo=row["key"])


def _not_anothers(tx, row, by):
    if row["person"] not in (None, by):
        whose = tx.one("SELECT name FROM people WHERE id = %(id)s", {"id": row["person"]})["name"]
        raise store.StoreError(f"{row['name']} is private to {whose}: only {whose} can change that, nothing was changed")


def share_repo(tx, path, by):
    """Make a repository everybody's again. False: it was."""
    row = _repo(tx, path)
    if row is None or row["person"] is None:
        return False
    _not_anothers(tx, row, by)
    _set_repo(tx, row, None, by, "shared")
    return True


def private_repo(tx, path, by):
    """Make a repository private to `by`; refused while somebody else has open work in it. False: it was."""
    store_repos.meet_in(tx, path)
    row = _repo(tx, path)
    _not_anothers(tx, row, by)
    if row["person"] == by:
        return False
    other = tx.one("SELECT t.id, p.name FROM tasks t JOIN people p ON p.id = t.person WHERE t.repo IN (%(key)s, %(path)s) AND t.ended IS NULL "
                   "AND t.hidden_at IS NULL AND t.person <> %(by)s ORDER BY t.created LIMIT 1", {"key": row["key"], "path": row["path"], "by": by})
    if other:
        raise store.StoreError(f"{other['name']} has open work in {row['name']} ({other['id']}): nothing was changed")
    _set_repo(tx, row, by, by, "private")
    return True


def move_repo(tx, old, new, by):
    """The repository of the folder `old` lies in `new` now (`repo rename`): its row keeps its key, so whose it is and its tasks, goals and requests stay; the
    path in its list of clones changes. What lay in `new` before is gone: that repository's row loses the path. -> what `put_back` needs."""
    row, there = _repo(tx, old), _repo(tx, new)
    there = None if row and there and there["key"] == row["key"] else there
    for r in (row, there):
        if r:
            _not_anothers(tx, r, by)
    key = store_repos.change_in(tx, lambda rows: repoid.move_in(rows, old, new))
    tasks = tx.all("UPDATE tasks SET repo = %(key)s, version = version + 1, updated = now() WHERE repo = %(old)s RETURNING id, old.repo, old.updated",
                   {"old": old, "key": key})
    if row:
        _note(tx, by, f"{row['name']}: renamed to {os.path.basename(new)}", repo=key)
    return {"row": row, "there": there, "key": key, "name": os.path.basename(new), "tasks": tasks, "old": old, "new": new}


def put_back(tx, moved, by):
    """Undo a `move_repo` (its result): its rows and its tasks are as they were, also those of a repository that `new` was once."""
    if not moved["row"]:                                            # `move_repo` made it: it stays, for the folder where it was
        store_repos.change_in(tx, lambda rows: repoid.move_in(rows, moved["new"], moved["old"]))
    for r in (moved["row"], moved["there"]):
        if r:
            tx.run("UPDATE repos SET path = %(path)s, name = %(name)s, doc = %(doc)s WHERE key = %(key)s",
                   {"path": r["path"], "name": r["name"], "key": r["key"], "doc": r["doc"]})
    for t in moved["tasks"]:
        tx.run("UPDATE tasks SET repo = %(repo)s, updated = %(updated)s, version = version + 1 WHERE id = %(id)s AND repo = %(key)s",
               dict(t, key=moved["key"]))
    if moved["row"]:
        _note(tx, by, f"{moved['row']['name']}: not renamed to {moved['name']} after all", repo=moved["key"])


def rename_refusal(old, new):
    """For `termrepos._refusal`, before and after the panes stop: the reason when the store is on and is away, or one of the two
    folders is somebody else's private repository; else None."""
    if store.enabled():
        try:
            nobody_elses([old, new])
        except store.StoreError as e:
            return str(e)
    return None


def nobody_elses(paths):
    """StoreError when one of these folders is somebody else's private repository."""
    with store.reader() as r:
        who = me(r)
        for row in [_repo(r, p, "") for p in paths]:
            if row:
                _not_anothers(r, row, who)


def asks():
    """For `termrename`: who runs this command, for the detached helper, which cannot tell any more. None: the store is off."""
    return orch_ident.identity() if store.enabled() else None


def renamed(old, new, undos, asked=None):
    """For `termrename`, after the folder was moved: `move_repo`, when the store is on. Its undo goes to `undos` first: an error
    (a connection lost while saving, Ctrl-C) does not say that nothing was saved. The command was guarded when it began; its
    detached helper has left the pane, which `store.writer` would take for a worker, and gets who asked (`asks`) from the command."""
    if not store.enabled():
        return
    with store.reader() as r:
        who = me(r)
    w, sent = store.Writer(_actor(who, asked)), []                  # sent: the transaction's id and what it moved, once all but its COMMIT is done

    def undo():
        if not sent:
            return
        try:
            if w.saved(sent[0]):
                with w.transaction() as tx:
                    put_back(tx, sent[1], who)
        except store.StoreError as e:
            raise store.StoreError(f"the store may have {os.path.basename(old)} as {new} now ({e}); if it was private, run "
                                   f"ccbridge repo private {old} when the store is back") from e
    undos.append(undo)
    with w.transaction() as tx:
        moved = move_repo(tx, old, new, who)
        sent.extend((tx.at_core or tx.xid(), moved))


store_door_client.wrap(globals())
