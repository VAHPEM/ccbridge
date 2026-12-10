# -*- coding: utf-8 -*-
"""`orch list`: who the orchestrators are and what each one holds (README "Orchestrators talk").

One entry per orchestrator seen (`last_seen`) in the last SEEN_WINDOW or owning an open task / plan (task.json
`owner`): identity, repo, alive (a pane: its PTY host lives; an app chat: `last_seen` within APP_ALIVE), its open
plans and tasks with their state, its running jobs, the holds its jobs hold and those its queued tasks wait for, its
queued tasks, its merge-queue entries, its status line and the line's age. Read-only."""
import os
import time

from . import jobs, mergeq, orch_comm, orch_ident, resources, tasks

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


def gather(now=None):
    """-> [entry dict], alive ones first, then by identity."""
    now = time.time() if now is None else now
    st = orch_comm.statuses()
    live = orch_ident.live_panes()
    with jobs.ps_snapshot():
        ts = tasks.all_tasks()
        stat = {t.id: t.status() for t in ts}
        owned = {}
        for t in ts:
            own = t.data.get("owner")
            if isinstance(own, str) and own not in (orch_ident.UNKNOWN, "") and stat[t.id] not in tasks.FINAL:
                owned.setdefault(own, []).append(t)
        held = resources.holders()
        queued = resources.queued_oldest_first(ts, stat)
        running = jobs.active_jobs()
    merging = _merge_entries()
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
            "plans": [{"id": t.id, "state": stat[t.id], "title": t.data.get("title")} for t in mine
                      if t.data.get("mode") == "plan"],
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


def text(entries, me=None, now=None):
    now = time.time() if now is None else now
    if not entries:
        return "no orchestrator seen in the last 24 h or owning an open task"
    lines = []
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
