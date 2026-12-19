# -*- coding: utf-8 -*-
"""`orch list`: who the orchestrators are and what each one holds (README "Orchestrators talk").

One entry per orchestrator seen (`last_seen`) in the last SEEN_WINDOW or owning an open task / plan (task.json
`owner`): identity, repo, alive (a pane: its PTY host lives; an app chat: `last_seen` within APP_ALIVE), its open
plans and tasks with their state, its running jobs, the holds its jobs hold and those its queued tasks wait for, its
queued tasks, its merge-queue entries, its status line and the line's age. A dossier without an `owner` is listed
under its derived owner (`orch_owner.derived_owner` / `effective_owner`); each plan carries its owner, next action and
whether it is orphaned (`orch_owner.orphans`, computed once per call), each identity its `orphaned` plan ids, and the
text starts with an `orphan plans` block. Read-only."""
import os
import re
import sys
import time

from . import config, jobs, mergeq, names, orch_comm, orch_ident, orch_owner, resources, tasks

ID_IN_TEXT = re.compile(r"(?<![\w\[-])(?<!· )t\d{4}-\d{6}-[a-z0-9][a-z0-9-]*[a-z0-9]")

SEEN_WINDOW = 24 * 3600
APP_ALIVE = 30 * 60


def _age(seconds):
    s = max(0, int(seconds))
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}m" if s < 86400 \
        else f"{s // 86400}d"


def _merge_entries():
    """{task id: "queued in NAME" | "merging in NAME"} of every merge queue."""
    out = {}
    for n in mergeq.names():
        st = mergeq.read(n)
        for e in st.get("queue") or ():
            if isinstance(e, dict) and e.get("task"):
                out[e["task"]] = f"queued in {n}"
        b = st.get("running") or {}
        for tid in (b.get("tasks") or [e.get("task") for e in b.get("entries") or () if isinstance(e, dict)]):
            if tid:
                out[tid] = f"merging in {n}"
    return out


def gather(now=None, keep=None):
    """-> [entry dict], alive ones first, then by identity. `keep` (a dict) gets this call's tasks by id (`tasks`),
    holders (`held`) and queued tasks (`queued`), for a caller that needs more of them (`who`)."""
    now = time.time() if now is None else now
    st = orch_comm.statuses()
    live = orch_ident.live_panes()
    with jobs.ps_snapshot():
        ts = tasks.all_tasks()
        stat = {t.id: t.status() for t in ts}
        owned = {}
        for t in ts:
            if stat[t.id] not in tasks.FINAL:
                own = owner_of(t)
                if own and own != orch_ident.UNKNOWN:
                    owned.setdefault(own, []).append(t)
        held = resources.holders()
        queued = resources.queued_oldest_first(ts, stat)
        running = jobs.active_jobs()
    if keep is not None:
        keep.update(tasks={t.id: t for t in ts}, held=held, queued=queued)
    merging = _merge_entries()
    orphan = _orphans(now)
    names = {k for k, v in st.items() if now - float(v.get("last_seen") or 0) <= SEEN_WINDOW} | set(owned)
    names.discard(orch_ident.UNKNOWN)
    out = []
    for me in names:
        rec, mine = st.get(me) or {}, owned.get(me, [])
        ids = {t.id for t in mine}
        seen = float(rec.get("last_seen") or 0)
        alive = me in live if not me.startswith("app:") else bool(seen) and now - seen <= APP_ALIVE
        repos = sorted({t.data.get("repo") for t in mine if t.data.get("repo")})
        repo = live.get(me) or rec.get("repo") or (repos[0] if len(repos) == 1 else None)
        holds = sorted({r for r, hs in held.items() for _j, tid in hs if tid in ids})
        waits = sorted({b[0] for t in queued if t.id in ids
                        for b in resources.blockers(t.id, resources.task_holds(t), held, queued)})
        out.append({
            "identity": me, "repo": repo, "repos": repos, "alive": alive, "last_seen": seen or None,
            "plans": [_plan(t, stat[t.id], orphan.get(t.id)) for t in mine if t.data.get("mode") == "plan"],
            "orphaned": [t.id for t in mine if t.id in orphan],
            "tasks": [{"id": t.id, "state": stat[t.id], "title": t.data.get("title"),
                       "repo": t.data.get("repo")} for t in mine if t.data.get("mode") != "plan"],
            "jobs": [{"id": j.id, "task": j.meta.get("task")} for j in running if j.meta.get("task") in ids],
            "holds": holds, "waits_for": waits,
            "queued": [t.id for t in queued if t.id in ids],
            "merge": [{"task": tid, "state": what} for tid, what in sorted(merging.items()) if tid in ids],
            "status": rec.get("text"), "status_ts": rec.get("ts"),
        })
    out.sort(key=lambda e: (not e["alive"], e["identity"]))
    return out


def _merge_places():
    """{task id: (queue name, place)}: 1 = next in its queue, 0 = merging now."""
    out = {}
    for n in mergeq.names():
        st = mergeq.read(n)
        for i, e in enumerate([e for e in st.get("queue") or () if isinstance(e, dict) and e.get("task")]):
            out.setdefault(e["task"], (n, i + 1))
        b = st.get("running") or {}
        for tid in (b.get("tasks") or [e.get("task") for e in b.get("entries") or () if isinstance(e, dict)]):
            if tid:
                out[tid] = (n, 0)
    return out


def _questions(t):
    """Open questions in the task's beacon run (its graph.json, the board's cached reader); 0 when none / unknown."""
    from . import webread                     # here: the board's reader, cached by the file's stat
    run = t.data.get("beacon_" + "run") if t is not None else None
    g = webread.read_graph(os.path.join(run, "graph.json")) if isinstance(run, str) and run else None
    return len(g.get("questions") or ()) if isinstance(g, dict) else 0


def who(now=None):
    """The Log tab's "who is doing what" rows (`logwho.who_table` words them): `gather`'s identity, repo(s), alive,
    last seen, status line and open plans ({"id", "state"}), plus `waits`: per queued task {"task", "what": "hold",
    "hold"} (a hold another task has or is first in line for) or {"task", "what": "slot"} (no hold in the way: a job
    slot), per merge-queue entry {"task", "what": "merge", "queue", "pos"} (1 = next, 0 = merging now), per open
    task or plan with open questions {"task", "what": "question", "count"}. Read-only."""
    k = {}
    entries = gather(now, keep=k)
    places = _merge_places()
    out = []
    for e in entries:
        waits = []
        for tid in e["queued"]:
            t = k["tasks"].get(tid)
            bl = resources.blockers(tid, resources.task_holds(t), k["held"], k["queued"]) if t is not None else []
            waits += [{"task": tid, "what": "hold", "hold": r} for r in sorted({b[0] for b in bl})] \
                or [{"task": tid, "what": "slot"}]
        for m in e["merge"]:
            if m["task"] in places:
                q, pos = places[m["task"]]
                waits.append({"task": m["task"], "what": "merge", "queue": q, "pos": pos})
        for item in e["plans"] + e["tasks"]:
            n = _questions(k["tasks"].get(item["id"]))
            if n:
                waits.append({"task": item["id"], "what": "question", "count": n})
        out.append({"identity": e["identity"], "repo": e["repo"], "repos": e["repos"], "alive": e["alive"],
                    "last_seen": e["last_seen"], "status": e["status"], "status_ts": e["status_ts"],
                    "plans": [{"id": p["id"], "state": p["state"]} for p in e["plans"]], "waits": waits})
    return out


def owner_of(t):
    """Who `t` is listed under: its `owner`; else a plan's derived owner (`legacy-unknown` when none), a task's or
    review's plan owner (`effective_owner`). None: nobody."""
    own = t.data.get("owner")
    if isinstance(own, str) and own:
        return own
    if t.data.get("mode") == "plan":
        return orch_owner.derived_owner(t)[0]
    return orch_owner.effective_owner(t)


def _orphans(now):
    """{plan id: orphan record} of `orch_owner.orphans`; {} when it cannot tell (the list shows the rest)."""
    try:
        return {o["plan"]: o for o in orch_owner.orphans(config.load(), now=now)}
    except Exception:  # noqa: BLE001 - the orphan check is a view
        return {}


def _plan(t, state, orphan):
    o, src = orch_owner.derived_owner(t)
    return {"id": t.id, "state": state, "title": t.data.get("title"), "repo": t.data.get("repo"), "owner": o,
            "owner_source": src, "next": orch_owner.next_text(t.data) or None,
            "orphan": {"last_seen": orphan.get("last_seen"), "why": orphan.get("why")} if orphan else False}


def orphan_block(entries, now):
    """The `orphan plans` lines: plan id, title, repo, owner, last seen, next action, the adopt hint."""
    out = []
    for e in entries:
        for p in e["plans"]:
            if p.get("orphan"):
                seen = p["orphan"].get("last_seen")
                seen = f"{_age(now - seen)} ago" if seen else "never"
                nxt = f'"{p["next"]}"' if p.get("next") else "none"
                out.append(f'  {p["id"]} "{p["title"] or ""}" repo {os.path.basename(p["repo"] or "") or "?"}, '
                           f'owner {p["owner"]}, last seen {seen}; next: {nxt}')
    if out:
        out.insert(0, 'orphan plans (another orchestrator of the same repo: ccbridge plan adopt <id> --why "..."):')
    return out


def named(tid, tail=False):
    """`orch_board.named` (`P5 · T3 · <id>`): imported late: orch_board -> orch_headsup -> this module."""
    from .orch_board import named as board_named
    return board_named(tid, tail)


def named_text(text):
    """A message's text for `orch inbox` / `orch thread`: each numbered task / plan id outside `code` gets its name
    in front (`P5 · T3 · t1211-...`), so a command quoted in backticks stays copyable."""
    parts = str(text or "").split("`")
    return "`".join(p if i % 2 else ID_IN_TEXT.sub(lambda m: named(m.group(0)), p) for i, p in enumerate(parts))


def text(entries, me=None, now=None):
    now = time.time() if now is None else now
    if not entries:
        return "no orchestrator seen in the last 24 h or owning an open task"
    lines = orphan_block(entries, now)
    for e in entries:
        seen = f"seen {_age(now - e['last_seen'])} ago" if e["last_seen"] else "never seen"
        repo = os.path.basename(e["repo"]) if e["repo"] else ", ".join(os.path.basename(r) for r in e["repos"]) or "?"
        lines.append(f"{e['identity']}{' (you)' if e['identity'] == me else ''}: repo {repo}, "
                     f"{'alive' if e['alive'] else 'not alive'}, {seen}")
        if e["status"]:
            lines.append(f"  status: {e['status']}" + (f" ({e['status_ts']})" if e["status_ts"] else ""))
        for key in ("plans", "tasks"):
            if e[key]:
                lines.append(f"  {key}: " + ", ".join(f"{named(t['id'])} {t['state']}" for t in e[key]))
        if e.get("orphaned"):
            lines.append("  orphaned: " + ", ".join(named(o) for o in e["orphaned"]))
        for p in e["plans"]:
            if p.get("next"):
                lines.append(f'  next ({named(p["id"])}): "{p["next"]}"')
        if e["jobs"]:
            lines.append("  jobs: " + ", ".join(f"{j['id']} ({named(j['task'])})" for j in e["jobs"]))
        if e["holds"] or e["waits_for"]:
            lines.append(f"  holds: {', '.join(e['holds']) or '-'}; waits for: {', '.join(e['waits_for']) or '-'}")
        if e["queued"]:
            lines.append("  queued: " + ", ".join(named(q) for q in e["queued"]))
        if e["merge"]:
            lines.append("  merge queue: " + ", ".join(f"{named(m['task'])} {m['state']}" for m in e["merge"]))
    return "\n".join(lines)


def summary(me=None, now=None):
    """The board's one line: `orchestrators: A, B (alive) ...; you: X, N unread`."""
    now = time.time() if now is None else now
    st, live = orch_comm.statuses(), orch_ident.live_panes()
    active = sorted(k for k, v in st.items() if k != orch_ident.UNKNOWN and (
        k in live if not k.startswith("app:") else now - float(v.get("last_seen") or 0) <= APP_ALIVE))
    active += sorted(k for k in live if k not in active)
    line = "orchestrators: " + (", ".join(active) if active else "none active")
    if me and me != orch_ident.UNKNOWN:
        line += f"; you: {me}, {len(orch_comm.unread(me)[0])} unread"
    else:
        line += "; you: unknown (`ccbridge orch --help`)"
    return line


# --- collision threads: replies required (README "Orchestrators talk") ------------------------------------------
# `orch_headsup` keeps one record per collision thread in headsup.json (`threads`: root, ids, owners, answered, tasks,
# subject, ts, reminders, reminded); `replies` runs inside its locked round (the file's only writer), `pending` reads.
class _Answers(orch_comm.Reader):
    """Every message that answers another (`re` set), whoever it is from or to."""

    def __init__(self):
        super().__init__("", None)
        self.tags = [b'"re": "']

    def mine(self, m):
        return isinstance(m.get("re"), str)


def _mark_now():
    """The active message file's end: where the answers' scan starts (nothing before a first thread answers it)."""
    try:
        s = os.stat(orch_comm.root() / orch_comm.MSG)
        return {"ino": s.st_ino, "off": s.st_size}
    except OSError:
        return {"ino": None, "off": 0}


def _apply(threads, msgs):
    """Answers into their threads (in place): each joins its thread's ids; its sender, if an owner, has answered."""
    idx = {mid: k for k, t in threads.items() for mid in t.get("ids") or ()}
    for m in msgs:
        k = idx.get(m.get("re"))
        if k is None or m["id"] in idx:
            continue
        t = threads[k]
        t["ids"] = list(t.get("ids") or ()) + [m["id"]]
        idx[m["id"]] = k
        if m.get("from") in (t.get("owners") or ()) and m["from"] not in (t.get("answered") or ()):
            t["answered"] = list(t.get("answered") or ()) + [m["from"]]


def missing(t):
    return [o for o in t.get("owners") or () if o not in (t.get("answered") or ())]


def replies(st, now, cfg, post):
    """Inside `orch_headsup`'s locked round: answers since the last scan, then the reminders due: the first after
    `heads_up_reply_min` without an owner's answer, then at most one every `heads_up_reply_repeat_min`."""
    threads = st["threads"]
    if not isinstance(st.get("scan"), dict) or not threads:
        st["scan"] = _mark_now()        # no thread yet: nothing earlier can answer one
        return
    msgs, st["scan"] = _Answers().since(st["scan"])
    _apply(threads, msgs)
    first, again = cfg.get("heads_up_reply_min", 15) * 60, cfg.get("heads_up_reply_repeat_min", 60) * 60
    for t in threads.values():
        miss, last = missing(t), t.get("reminded")
        if not miss or (now - float(t.get("ts") or now) < first if last is None else now - float(last) < again):
            continue
        n = int(t.get("reminders") or 0) + 1
        m = post(miss, f"Reminder {n}: {t.get('subject') or 'a collision'}. You have not replied in this thread yet; "
                       "please agree here who merges first.", re=t["root"])
        if m:
            t["ids"] = list(t.get("ids") or ()) + [m["id"]]
            t["reminded"], t["reminders"] = now, n


def pending(me):
    """Collision threads still waiting for `me`'s answer (read-only): headsup.json's threads, plus the answers
    written since its last scan, minus threads one of whose tasks is closed. -> [{"root", "subject", "reminders"}]."""
    if not me or me == orch_ident.UNKNOWN:
        return []
    from . import orch_headsup
    st = jobs.read_json(config.orch_dir() / orch_headsup.STATE, {})
    threads = st.get("threads") if isinstance(st, dict) else None
    mine = {k: dict(t) for k, t in (threads if isinstance(threads, dict) else {}).items()
            if isinstance(t, dict) and isinstance(t.get("root"), str) and me in missing(t)}
    if mine and isinstance(st.get("scan"), dict):
        _apply(mine, _Answers().since(st["scan"])[0])
    out = []
    for t in mine.values():
        if me in missing(t) and not any(
                tasks.Task(config.tasks_dir() / x).data.get("status") in orch_headsup.CLOSED
                for x in t.get("tasks") or () if isinstance(x, str) and x and "/" not in x):
            out.append({"root": t["root"], "subject": t.get("subject") or t["root"],
                        "reminders": int(t.get("reminders") or 0)})
    return out


def reply_line(p):
    """`reply needed: <subject> (reminded N times) - ccbridge orch thread <root>`."""
    r = p.get("reminders") or 0
    return (f"reply needed: {p['subject']}" + (f" (reminded {r} time{'s' if r > 1 else ''})" if r else "")
            + f" - ccbridge orch thread {p['root']}")


def unarmed(to):
    """The recipients `to` of a message (identities, `repo:<name>`, `all`) that are a running, idle Claude pane of this
    Mac with no watch armed: the message does not wake it. -> {identity: does another background command run there,
    whose end wakes it?}, never the caller's own.
    Ask BEFORE the send: an armed `watch --once` ends as it prints the message. What cannot be read (no hook record, a
    failed `ps`) is left out. Never raises: a message never waits for it."""
    try:
        from . import orch_base, termrestart, termscan
        to, out = [to] if isinstance(to, str) else list(to or ()), {}
        if not any(t in ("all", orch_ident.OVERVIEW) or orch_ident.PANE_RE.match(t) or t.startswith("repo:") for t in to):
            return {}                                       # app chats only: no process is looked at
        with termscan.one_table():
            for d, _tag, _start in orch_base._known_pane_hosts().values():
                ident, repo = orch_ident.pane_of_dir(d) or (None, "")
                if not ident or not ({ident, "all", f"repo:{os.path.basename(repo)}"} & set(to)):
                    continue
                act = jobs.read_json(d / "activity.json", {})
                if not (isinstance(act, dict) and act) or termrestart._turn(act):
                    continue
                got = termscan.scan(d)
                if got is not None and termscan.armed(d) is False:
                    out[ident] = bool(got["shells"])
        me = orch_ident.identity() if out else None
        return {k: out[k] for k in sorted(out) if k != me}
    except Exception as e:  # noqa: BLE001
        print(f"orch msg: watch check: {type(e).__name__}: {e}", file=sys.stderr)
        return {}


def unarmed_line(who, from_ve=False):
    """The one line `orch msg` adds for `unarmed` recipients `who` ("" when there are none); `from_ve`: Ve has to type
    in those that nothing else wakes."""
    if not who:
        return ""
    it, stuck = "it reads" if len(who) == 1 else "they read", [k for k, wakes in who.items() if not wakes]
    pane = ", ".join(stuck) if len(stuck) < len(who) else "that pane" if len(who) == 1 else "those panes"
    return (f"{', '.join(who)}: no watch armed: {it} this at {'its' if len(who) == 1 else 'their'} next turn"
            + (f"; Ve has to type in {pane}" if from_ve and stuck else ""))
