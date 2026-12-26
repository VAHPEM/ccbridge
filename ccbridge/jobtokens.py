# -*- coding: utf-8 -*-
"""Token usage per job, task and plan, and the Factory's token alert.

A job's usage is read from its session files (`jobscan`): a `claude` job's `stream.jsonl`, a `beacon` job's sessions =
the run's `sessions/*.jsonl` that were not there when its runner started (`runner` records their names in the meta,
`token_sessions_before`), and each session's transcripts (main + subagents, `jobscan.transcripts`). With transcripts,
every assistant message id of the job (its stream files' and the transcripts' from its time) counts once as the
transcript records it (final output, model, cache-write TTL), priced by `jobscan.PRICES`; the session's usd is that
or the session's own `total_cost_usd`, the larger. Without, the last `result`'s `modelUsage` counts (every turn and
subagent; a running total that `--resume` restores, so less the session's total before the job: `_prior`; a `result`
without it: its `usage`, the last turn only) plus the messages after it (a stopped, lost or failed job's last turn),
priced. The runner stores the sum in `result.json` (`usage`) at the job's end, whatever the end; a running job, and one
whose runner died without `result.json` (lost), is measured from its files, a lost one only up to the next job on its
run / session (`_next`); an ended job whose `result.json` has no usage (older ccbridge) shows nothing; a stored usage
is never recomputed. A resumed session (one file per invocation, one `session_id`) counts once: its cost is the larger
of its largest running total (`usd_by_session`) and the sum of its jobs' own spend (`usd_own_by_session`), also across
jobs.

A usage: {"input", "output", "cache_read", "cache_write", "total" (their sum), "usd" (cost equivalent, None when no
session reported one and no message names a priced model), "usd_note" (only when usd is None or leaves a model out:
why), "sessions", "ctx" (the largest last-turn context of its sessions), "usd_by_session", "usd_own_by_session"}. A
task's usage sums its
jobs', a plan's its linked tasks'. `alerts` names the jobs / tasks past the config thresholds (`usage_job_usd_max`,
`usage_job_ctx_max`, `usage_task_usd_max`)."""
import math
import os
import sys
import time

from . import jobfind, jobs, jobscan, localmodel, store_usage, tasks, webusage

FIELDS = ("input", "output", "cache_read", "cache_write")
BEFORE_KEY = "token_sessions_before"
CUT_KEY = "cut_session"            # meta.json: the session ccbridge itself cut off (`mark_cut`)
SLACK = 5.0                        # seconds: a session file's name may say a later time than its job's end


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def session_names(run):
    """Names of a beacon run's session files now (sorted), [] when there is no folder."""
    d = os.path.join(run, "sessions") if isinstance(run, str) and run else ""
    try:
        return sorted(n for n in os.listdir(d) if n.endswith(".jsonl")) if d else []
    except OSError:
        return []


def _next(job, m):
    """The meta of the first job created after this one on the same beacon run (beacon) or Claude session (claude),
    or None: where a job without `ended_ts` (lost: its runner died) ended at the latest."""
    key = "beacon_run" if m.get("kind") == "beacon" else "session_id"
    val, own = m.get(key), (_num(m.get("created_ts")) or 0.0, job.id)
    if not isinstance(val, str) or not val:
        return None
    try:
        if tasks.on():
            others = jobs._store().metas(key, val)      # one question
        else:
            others = ((n, jobs.Job(job.dir.parent / n).meta) for n in sorted(os.listdir(job.dir.parent)) if n[:15] >= job.id[:15] and n != job.id)
    except OSError:
        return None
    best = None
    for n, o in others:
        if not isinstance(o, dict) or o.get(key) != val:
            continue
        k = (_num(o.get("created_ts")) or 0.0, n)
        if k > own and (best is None or k < best[0]):
            best = (k, o)
    return best[1] if best else None


def files(job, m, nxt=None):
    if m.get("kind") == "beacon":
        before = m.get(BEFORE_KEY)
        if not isinstance(before, list):        # started by an older runner: its sessions are not known
            return []
        before, run, end = set(before), m.get("beacon_run"), _num(m.get("ended_ts"))
        after = nxt.get(BEFORE_KEY) if nxt else None    # a lost job's sessions: those the next job found at its start
        after = set(after) if isinstance(after, list) else None
        if end is None and after is None and nxt:
            end = _num(nxt.get("started_ts"))
        # an ended job's sessions started before its end: later jobs of the run add theirs to the same folder
        return [os.path.join(run, "sessions", n) for n in session_names(run) if n not in before
                and (after is None or n in after) and (end is None or (webusage._name_ts(n) or 0) <= end + SLACK)]
    p = job.p("stream.jsonl")
    return [str(p)] if p.is_file() else []


def _prior(job, m):
    """{session: (usd, modelUsage counters or None, {model: USD}, {model: counters})} of the largest running total each session reached before this job: the
    run's session files from before its start (beacon), the parent job's stream (a `resume` job). Claude Code restores
    `total_cost_usd` and `modelUsage` on `--resume` (measured: 50 of 50 resumed files), so its results include them."""
    if m.get("kind") == "beacon":
        run, before = m.get("beacon_run"), m.get(BEFORE_KEY)
        paths = [os.path.join(run, "sessions", n) for n in before if isinstance(n, str) and os.path.basename(n) == n] \
            if isinstance(run, str) and run and isinstance(before, list) else []
    else:
        paths = [str(job.dir.parent / par / "stream.jsonl") for par in jobfind.chain(job, m)]
    out = {}
    for p in paths:
        r = jobscan.scan(p)
        if r is not None and r.sid and r.result:
            k = "sid:" + r.sid
            if k not in out or r.result[0] > out[k][0]:
                out[k] = (r.result[0], r.result[1], r.costs, r.models)
    return out


def measure(job, m=None):
    """The job's usage read from its session files and their transcripts now, or None when it has no session."""
    m = job.meta if m is None else m
    nxt = _next(job, m) if _num(m.get("ended_ts")) is None else None
    by = {}                                     # session -> its files' `jobscan.Rec`s, in file order
    for path in files(job, m, nxt):
        r = jobscan.scan(path)
        if r is not None and (r.msgs or r.result):
            by.setdefault("sid:" + r.sid if r.sid else "file:" + path, []).append(r)
    lo = _num(m.get("started_ts"))
    hi = _num(m.get("ended_ts")) or (_num(nxt.get("started_ts")) if nxt else None) or time.time()
    out, by_sid, own, unpriced, seen_usd, memo, models = empty(), {}, {}, set(), False, {}, {}

    def prior(s):                               # read only for a session without transcripts
        if "p" not in memo:
            memo["p"] = _prior(job, m)
        return memo["p"].get(s)

    for sid, recs in by.items():
        c, usd, mine, ctx = _session(sid, recs, m.get("cwd"), lo, hi, unpriced, prior, models)
        if not (sum(c) or usd):
            continue
        for k, v in zip(("input", "cache_write", "cache_read", "output"), c):
            out[k] += v
        seen_usd = seen_usd or usd is not None
        by_sid[sid], own[sid] = usd or 0.0, mine or 0.0
        out["ctx"] = max(out["ctx"], ctx)
    if not by_sid:
        return None
    out["sessions"] = len(by_sid)
    out["total"] = sum(out[k] for k in FIELDS)
    out["usd_by_session"], out["usd_own_by_session"] = by_sid, own
    out["usd"] = sum(by_sid.values()) if seen_usd else None
    if unpriced:
        out["usd_note"] = "no price for " + ", ".join(sorted(unpriced)) + ": those tokens are not in usd"
    elif not seen_usd:
        out["usd_note"] = "no session reported a cost and no message names a priced model"
    if tasks.on():
        out["models"] = store_usage.split(models, localmodel.is_local(m))       # for the events of its end
    return localmodel.usage(m, out)


# --- cut sessions: what a REQ's budget leaves out (`tasks.run_counts`, the board's `webeureka._run_usage`) --------
def mark_cut(job, by, bt=None):
    """Note in the job's own meta.json the session that ran when ccbridge cut the job: {"file", "usd", "by", "at"}; `usd`
    = what it spent that no result reports. For the callers that cut a job or start one again that was cut (a pause,
    Stop all, the recovery of boot `bt`), never from anything a worker writes: the job ended `stopped` / `lost` with
    `stop.requested`, or with the Mac. Never for a session that has its final result by now (or cannot be read): a
    worker can write that file later. Written once; never raises."""
    try:
        m, st = job.meta, job.status()
        if m.get("kind") != "beacon" or CUT_KEY in m or st not in ("stopped", "lost"):
            return
        if not job.stop_asked:
            if bt is None:
                from . import bootinfo
                bt = bootinfo.boot_ts()
            if bt is None or (_num(m.get("started_ts")) or _num(m.get("created_ts")) or bt) >= bt:
                return
        paths = files(job, m, _next(job, m) if _num(m.get("ended_ts")) is None else None)
        if not paths:
            return
        last, recs = paths[-1], [r for r in map(jobscan.scan, paths) if r is not None]
        r = jobscan.scan(last)
        if r is None or r.result:
            return
        sid = "sid:" + r.sid if r.sid else "file:" + last
        u = of_job(job, st) or measure(job, m) or {}
        usd = (u.get("usd_own_by_session") or {}).get(sid) or 0.0
        told = [x.result[0] for x in recs if x.result and x.sid and "sid:" + x.sid == sid]
        if told:                                # resumed inside the job: its results report a part already
            usd -= max(0.0, max(told) - _prior(job, m).get(sid, (0.0,))[0])
        job.update(**{CUT_KEY: {"file": os.path.basename(last), "usd": max(0.0, usd), "by": by, "at": jobs.now_iso()}})
    except Exception as e:  # noqa: BLE001 - never keeps a stop or a start from going on; the session then counts
        print(f"cut session of {job.id} not noted: {type(e).__name__}: {e}", file=sys.stderr)


def tally(rows, metas, costs):
    """What a run used: `rows` [(file name, session id, largest total_cost_usd, ended on a limit, has a result)] of its
    session files, its jobs' `metas` and `cost_usd`. -> {"sessions", "usd"} of the REQ's budget (a cut session without
    a result is no session, its dollars count) and {"beacon_sessions", "beacon_usd"}: beacon's own count of the run."""
    cuts = {}
    for m in metas:
        c = m.get(CUT_KEY) if isinstance(m, dict) else None
        if isinstance(c, dict) and isinstance(c.get("file"), str):
            cuts[c["file"]] = max(0.0, _num(c.get("usd")) or 0.0)
    n, cut, cut_usd, per_id = 0, 0, 0.0, {}
    for name, sid, usd, limited, ended in rows:
        n += not limited
        if name in cuts and not ended:
            cut, cut_usd = cut + 1, cut_usd + cuts[name]
        if usd is not None:
            per_id[sid or name] = max(usd, per_id.get(sid or name, 0.0))
    base = max(sum(per_id.values()), max(costs, default=0.0)) if per_id else sum(costs)
    return {"sessions": n - cut, "usd": base + cut_usd, "beacon_sessions": n, "beacon_usd": base}


def stored(job):
    """What the runner adds to `result.json` at the job's end: {"usage": ...}, or {"usage_note": why} when the job has
    no session to count (never started, or its child wrote nothing)."""
    u = measure(job, dict(job.meta, ended_ts=time.time()))      # it ends now: no question who came after it
    if u is not None:
        return {"usage": u}
    return {"usage_note": "no usage: the job has no session file with a message or result"
            + ("" if job.meta.get("kind") != "beacon" or isinstance(job.meta.get(BEFORE_KEY), list)
               else " (its sessions were not recorded at its start)")}


def _session(sid, recs, cwd, lo, hi, unpriced, prior=None, models=None):
    """(counters (in, cw, cr, out) of this job, the session's usd (running total) or None, this job's own usd or None,
    last main-thread context) of one session's files of this job. With Claude Code's transcripts: every message of
    the job's stream files plus the transcript's (subagents' too) from the job's time, each id once, counted and
    priced as the transcript records it (own); the running total is that or Claude Code's `total_cost_usd`, the
    larger (an unpriced model, earlier jobs of a resumed session). Without: the last `result` with `modelUsage` (a
    running total over the session's life: all turns, subagents and, resumed, earlier invocations) less the running total
    before this job (`prior(sid)`, `_prior`), else each file's `usage` (an older Claude Code: its last turn), plus the
    messages no result covers, priced."""
    res = [r.result[0] for r in recs if r.result]
    stream = {}
    for r in recs:
        for k, v in r.msgs.items():
            stream.setdefault(k, v)
    tmsgs = {}
    for p in (jobscan.transcripts(sid[4:], cwd) if sid.startswith("sid:") else []):
        t = jobscan.scan(p)
        if t is not None:
            tmsgs.update(t.msgs)
    if tmsgs:
        ids = set(stream) | {k for k, v in tmsgs.items()
                             if lo is not None and v[6] is not None and lo <= v[6] <= hi}   # no margin: a resume may follow at once
        all_ = [tmsgs.get(k) or stream[k] for k in ids]
        c, mine = _sum(all_, unpriced)
        usd = max(mine or 0.0, max(res)) if res else mine
    else:
        c, extra, base = (0, 0, 0, 0), None, prior(sid) if prior and res else None
        cum = max((i for i, r in enumerate(recs) if r.result and r.result[1] is not None), default=-1)
        if cum >= 0:                            # a running total: this job's share is it less the one before the job
            b = base[1] if base and base[1] else (0, 0, 0, 0)
            c = tuple(max(0, a - x) for a, x in zip(recs[cum].result[1], b))
        for i, r in enumerate(recs):
            if i < cum:                         # inside the later running total
                continue
            if r.result and i > cum:
                c = tuple(a + b for a, b in zip(c, r.result[2]))
            done = r.result[3] if r.result else 0
            tc, tusd = _sum([v for v in r.msgs.values() if v[0] >= done], unpriced)
            c = tuple(a + b for a, b in zip(c, tc))
            extra = tusd if extra is None else extra + (tusd or 0.0)
        usd = mine = extra
        if res:
            usd = max(res) + (extra or 0.0)
            mine = max(0.0, max(res) - (base[0] if base else 0.0)) + (extra or 0.0)
    if models is not None:
        models[sid] = store_usage.of_session(recs, all_) if tmsgs else store_usage.of_session(recs, None, cum, base, mine)
    main = [(v[0], k) for k, v in recs[-1].msgs.items() if v[5]]
    last = None
    if main:
        k = max(main)[1]
        last = tmsgs.get(k) or recs[-1].msgs[k]
    return c, usd, mine, (last[2][0] + last[2][1] + last[2][2]) if last else 0


def _sum(msgs, unpriced):
    """(counters, usd or None when no message has a priced model) of message records."""
    c, usd = [0, 0, 0, 0], None
    for v in msgs:
        c = [a + b for a, b in zip(c, v[2])]
        p = jobscan.price(v)
        if p is not None:
            usd = (usd or 0.0) + p
        elif sum(v[2]):
            unpriced.add(v[1] if isinstance(v[1], str) else "messages naming no model")
    return tuple(c), usd


def empty():
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0, "usd": None, "sessions": 0,
            "ctx": 0, "usd_by_session": {}, "usd_own_by_session": {}}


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
    if isinstance(u.get("usd_note"), str):
        out["usd_note"] = u["usd_note"][:300]
    for f in ("usd_by_session", "usd_own_by_session"):
        by = u.get(f)
        if isinstance(by, dict):
            for k, v in by.items():
                v = _num(v)
                if isinstance(k, str) and v is not None and v >= 0:
                    out[f][k] = v
    return localmodel.keep(u, out)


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
    job's session, `ccbridge resume`) counts once: its cost is the larger of its running totals (`usd_by_session`)
    and the sum of each job's own spend (`usd_own_by_session`: a stopped later job has no running total; a usage
    stored before it existed adds none), its counters add (each job counts its own)."""
    if a is None or b is None:
        return a if b is None else b
    out = {k: a[k] + b[k] for k in FIELDS + ("total",)}
    ba, bb = a.get("usd_by_session") or {}, b.get("usd_by_session") or {}
    own = dict(a.get("usd_own_by_session") or {})
    for k, v in (b.get("usd_own_by_session") or {}).items():
        own[k] = own.get(k, 0.0) + v
    by = dict(ba)
    for k, v in bb.items():
        by[k] = max(by.get(k, 0.0), v)
    for k in by:
        by[k] = max(by[k], own.get(k, 0.0))
    rest = [x["usd"] - sum(m.values()) for x, m in ((a, ba), (b, bb)) if x["usd"] is not None]   # not per session
    out["usd"] = None if a["usd"] is None and b["usd"] is None else sum(by.values()) + sum(r for r in rest if r > 1e-9)
    out["sessions"] = a["sessions"] + b["sessions"] - len(set(ba) & set(bb))
    out["usd_by_session"], out["usd_own_by_session"] = by, own
    out["ctx"] = max(a["ctx"], b["ctx"])
    return localmodel.merged(a, b, out)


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
        if tasks.on() or (root / tid / "task.json").is_file():
            total = add(total, of_task(tasks.Task(root / tid)))
    return total


def of_view(t):
    """A board view's usage: a plan's linked tasks', else the task's own jobs'."""
    return of_plan(t) if t.data.get("mode") == "plan" else of_task(t)


def short(u):
    """The board line's part: `tok 1.2M` (+ ` $3.40`), "" without usage."""
    if not u or not u.get("total"):
        return localmodel.text(u, "")
    return localmodel.text(u, f"tok {webusage.compact(u['total'])}" + (f" ${u['usd']:.2f}" if u.get("usd") is not None else ""))


def line(u):
    """`task show`'s line: every counter, the cost equivalent and the sessions."""
    if not u or not u.get("total"):
        return localmodel.text(u, "", True)
    c = webusage.compact
    return localmodel.text(u, f"tokens {c(u['total'])} (in {c(u['input'])} · out {c(u['output'])} · cache read {c(u['cache_read'])}"
            f" · cache write {c(u['cache_write'])})" + (f" · ${u['usd']:.2f}" if u.get("usd") is not None else "")
            + f" · {u['sessions']} session{'s' if u['sessions'] != 1 else ''}", True)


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
