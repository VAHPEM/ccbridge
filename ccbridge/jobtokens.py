# -*- coding: utf-8 -*-
"""Token usage per job, task and plan, and the Factory's token alert.

A job's usage is read by the run board's own stream-json reader (`webusage.session`: a session's `result` usage and
`total_cost_usd`, else its assistant messages, each `message.id` once): a `claude` job's `stream.jsonl`, a `beacon`
job's sessions = the run's `sessions/*.jsonl` that were not there when its runner started (`runner` records their
names in the meta, `token_sessions_before`). The runner stores the sum in `result.json` (`usage`) at the job's end; a
running job, and one whose runner died without `result.json` (lost), is measured from its files; an ended job whose
`result.json` has no usage (older ccbridge) shows nothing. A resumed session (one file per invocation, one
`session_id`) counts once: its cost is its largest running total (`usd_by_session`, also across jobs).

A usage: {"input", "output", "cache_read", "cache_write", "total" (their sum), "usd" (cost equivalent, None when no
session reported one), "sessions", "ctx" (the largest last-turn context of its sessions)}. A task's usage sums its
jobs', a plan's its linked tasks'. `alerts` names the jobs / tasks past the config thresholds (`usage_job_usd_max`,
`usage_job_ctx_max`, `usage_task_usd_max`)."""
import math
import os
import re

from . import webusage

FIELDS = ("input", "output", "cache_read", "cache_write")
BEFORE_KEY = "token_sessions_before"
SID_HEAD = 1 << 20                 # bytes read for a session file's `session_id` (the init line comes first)
_SID = re.compile(rb'"session_id"\s*:\s*"([^"\\]{1,200})"')
_sids = {}                         # path -> session id (a file's session never changes)


def session_id(path):
    """The Claude session a stream file belongs to (its first `session_id`), else the path itself: a resumed
    session writes one file per invocation, all with the same id."""
    sid = _sids.get(path)
    if sid is None:
        try:
            with open(path, "rb") as f:
                m = _SID.search(f.read(SID_HEAD))
        except OSError:
            return "file:" + path
        if not m:
            return "file:" + path              # not written yet: looked up again next time
        sid = _sids[path] = "sid:" + m.group(1).decode("utf-8", "replace")
    return sid


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def session_names(run):
    """Names of a beacon run's session files now (sorted), [] when there is no folder."""
    d = os.path.join(run, "sessions") if isinstance(run, str) and run else ""
    try:
        return sorted(n for n in os.listdir(d) if n.endswith(".jsonl")) if d else []
    except OSError:
        return []


def files(job, m):
    if m.get("kind") == "beacon":
        before = m.get(BEFORE_KEY)
        if not isinstance(before, list):        # started by an older runner: its sessions are not known
            return []
        before = set(before)
        run = m.get("beacon_run")
        return [os.path.join(run, "sessions", n) for n in session_names(run) if n not in before]
    p = job.p("stream.jsonl")
    return [str(p)] if p.is_file() else []


def measure(job, m=None):
    """The job's usage read from its session files now, or None when it has none."""
    m = job.meta if m is None else m
    out, seen_usd, by_sid = empty(), False, {}
    for path in files(job, m):
        s = webusage.session(path)        # the board's cache: a live job is read on from where it stopped
        if s is None:
            continue
        inp, cache_write, cache_read, output = s.counters()
        if not (inp or cache_write or cache_read or output):
            continue
        out["input"] += inp
        out["cache_write"] += cache_write
        out["cache_read"] += cache_read
        out["output"] += output
        sid = session_id(path)
        if s.result is not None:        # a resumed session's `total_cost_usd` is its running total: the largest counts
            seen_usd = True
            by_sid[sid] = max(by_sid.get(sid, 0.0), s.usd)
        else:
            by_sid.setdefault(sid, 0.0)
        last = [v for v in s.ctx if v is not None]
        if last:
            out["ctx"] = max(out["ctx"], last[-1])
    if not by_sid:
        return None
    out["sessions"] = len(by_sid)
    out["total"] = sum(out[k] for k in FIELDS)
    out["usd_by_session"] = by_sid
    out["usd"] = sum(by_sid.values()) if seen_usd else None
    return out


def empty():
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0, "usd": None, "sessions": 0,
            "ctx": 0, "usd_by_session": {}}


def clean(u):
    """A stored usage made safe to add and print (a hand-edited or partial `result.json`), or None."""
    if not isinstance(u, dict):
        return None
    out = empty()
    for k in FIELDS + ("sessions", "ctx"):
        v = _num(u.get(k))
        out[k] = int(v) if v is not None and v >= 0 else 0
    usd = _num(u.get("usd"))
    out["usd"] = usd if usd is not None and usd >= 0 else None
    out["total"] = sum(out[k] for k in FIELDS)
    by = u.get("usd_by_session")
    if isinstance(by, dict):
        for k, v in by.items():
            v = _num(v)
            if isinstance(k, str) and v is not None and v >= 0:
                out["usd_by_session"][k] = v
    return out


_files = files          # its earlier name


def of_job(job, st=None):
    """The stored usage of an ended job; measured now for a live one and for one whose runner ended without its
    `result.json` (lost: a reboot, a killed runner): its session files still hold what it spent. None for an old job
    (a `result.json` without usage) or one with no session."""
    try:
        r = job.result
        stored = clean(r.get("usage")) if isinstance(r, dict) else None
        if stored is not None:
            return stored
        st = job.status() if st is None else st
        if st in ("starting", "running") or not isinstance(r, dict):
            return measure(job)
    except (OSError, ValueError):
        return None
    return None


def add(a, b):
    """The sum of two usages (None counts as nothing; both None: None). A session in both (a job resuming another
    job's session, `ccbridge resume`) counts once: its cost is the larger running total, its counters add (each
    invocation reports its own)."""
    if a is None or b is None:
        return a if b is None else b
    out = {k: a[k] + b[k] for k in FIELDS + ("total",)}
    ba, bb = a.get("usd_by_session") or {}, b.get("usd_by_session") or {}
    by = dict(ba)
    for k, v in bb.items():
        by[k] = max(by.get(k, 0.0), v)
    rest = [x["usd"] - sum(m.values()) for x, m in ((a, ba), (b, bb)) if x["usd"] is not None]   # not per session
    out["usd"] = None if a["usd"] is None and b["usd"] is None else sum(by.values()) + sum(r for r in rest if r > 1e-9)
    out["sessions"] = a["sessions"] + b["sessions"] - len(set(ba) & set(bb))
    out["usd_by_session"] = by
    out["ctx"] = max(a["ctx"], b["ctx"])
    return out


def of_task(t):
    total = None
    for j in t.jobs:
        total = add(total, of_job(j))
    return total


def of_plan(plan):
    """The sum over a plan's linked tasks (`links`: step -> task id, each task once); a link to a task that no
    longer exists counts as nothing."""
    from . import config, tasks
    data = plan.data
    links = data.get("links") if isinstance(data.get("links"), dict) else {}
    root, total = config.tasks_dir(), None
    for tid in sorted(set(v for v in links.values() if isinstance(v, str))):
        if not tid or os.path.basename(tid) != tid or tid in (".", "..") or tid == plan.id:
            continue
        if (root / tid / "task.json").is_file():
            total = add(total, of_task(tasks.Task(root / tid)))
    return total


def of_view(t):
    """A board view's usage: a plan's linked tasks', else the task's own jobs'."""
    return of_plan(t) if t.data.get("mode") == "plan" else of_task(t)


def short(u):
    """The board line's part: `tok 1.2M` (+ ` $3.40`), "" without usage."""
    if not u or not u.get("total"):
        return ""
    return f"tok {webusage.compact(u['total'])}" + (f" ${u['usd']:.2f}" if u.get("usd") is not None else "")


def line(u):
    """`task show`'s line: every counter, the cost equivalent and the sessions."""
    if not u or not u.get("total"):
        return ""
    c = webusage.compact
    return (f"tokens {c(u['total'])} (in {c(u['input'])} · out {c(u['output'])} · cache read {c(u['cache_read'])}"
            f" · cache write {c(u['cache_write'])})" + (f" · ${u['usd']:.2f}" if u.get("usd") is not None else "")
            + f" · {u['sessions']} session{'s' if u['sessions'] != 1 else ''}")


# --- the Factory's token alert (`tick` / `watch`: one line per job, one per task) ---------------------------------
def _limit(cfg, key):
    from . import config
    v = _num((cfg or {}).get(key))
    return v if v is not None and v > 0 else float(config.DEFAULTS[key])


def alerts(cfg, tid, job, job_status, task_usage):
    """[(signal, text)]: the task's last job over `usage_job_usd_max` / `usage_job_ctx_max` (signal `tokens:job:<id>`,
    once per job), the task's jobs together over `usage_task_usd_max` (signal `tokens:task`, once per task). The text
    holds no `;` (attention parts are joined by it) and says what to do."""
    out = []
    u = of_job(job, job_status) if job is not None else None
    if u:
        usd_max, ctx_max = _limit(cfg, "usage_job_usd_max"), _limit(cfg, "usage_job_ctx_max")
        over = []
        if u["usd"] is not None and u["usd"] > usd_max:
            over.append(f"${u['usd']:.2f} (over ${usd_max:.2f})")
        if u["ctx"] > ctx_max:
            over.append(f"context {webusage.compact(u['ctx'])} (over {webusage.compact(ctx_max)})")
        if over:
            if job_status in ("starting", "running"):
                act = (f"stop it at a checkpoint (`ccbridge stop {job.id}`), then `ccbridge task continue {tid}`, "
                       "or split the task")
            else:
                act = f"`ccbridge task continue {tid}` (a fresh session), or split the task"
            out.append((f"tokens:job:{job.id}", f"token alert: job {job.id} used " + " and ".join(over) + f": {act}"))
    task_max = _limit(cfg, "usage_task_usd_max")
    if task_usage and task_usage["usd"] is not None and task_usage["usd"] > task_max:
        out.append(("tokens:task", f"token alert: task total ${task_usage['usd']:.2f} (over ${task_max:.2f})"
                                   f": split the remaining work into smaller tasks, or stop at "
                                   f"a checkpoint and `ccbridge task continue {tid}`"))
    return out


def watch_text(tid, text, limit):
    """`watch`'s words for one alert text (`token alert: <who> used <over>: <action>` / `token alert: task total ...:
    <action>`, as `alerts` writes them; the action holds no ": ") so that `<tid>: <words>` fits `limit`: the full
    text, else the numbers and the action, else the action alone (it names the ids it needs)."""
    head, _, act = text.rpartition(": ")
    over = head.partition(" used ")[2] or head.partition("token alert: ")[2]
    for cand in (text, f"token alert ({over}): {act}" if over else ""):
        if cand and len(f"{tid}: {cand}") <= limit:
            return cand
    return f"token alert: {act}"
