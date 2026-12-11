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
import time

from . import config, jobs, mergeq, orch_comm, orch_ident, orch_owner, resources, tasks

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
                lines.append(f"  {key}: " + ", ".join(f"{t['id']} {t['state']}" for t in e[key]))
        if e.get("orphaned"):
            lines.append("  orphaned: " + ", ".join(e["orphaned"]))
        for p in e["plans"]:
            if p.get("next"):
                lines.append(f'  next ({p["id"]}): "{p["next"]}"')
        if e["jobs"]:
            lines.append("  jobs: " + ", ".join(f"{j['id']} ({j['task']})" for j in e["jobs"]))
        if e["holds"] or e["waits_for"]:
            lines.append(f"  holds: {', '.join(e['holds']) or '-'}; waits for: {', '.join(e['waits_for']) or '-'}")
        if e["queued"]:
            lines.append("  queued: " + ", ".join(e["queued"]))
        if e["merge"]:
            lines.append("  merge queue: " + ", ".join(f"{m['task']} {m['state']}" for m in e["merge"]))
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
