# -*- coding: utf-8 -*-
"""Where a job stands in Langfuse, and what ccbridge itself sends there: only while `traces_otlp_url` is set (`otlp`).

    session = plan, or the task when it has no plan
      trace = task                      id: `trace_id("task:" + id)`, so a link needs no lookup
        job                             sent at the job's end: result, versions, one cost entry per model
          claude_code.interaction ...   Claude Code's own spans, hung in by TRACEPARENT

A review's jobs go into the reviewed task's trace; a job without a task has a trace of its own, and a `resume` of it goes
into that one. Every id is computed from an id ccbridge already has. Names carry no titles: `t1224-231734`, not the words
behind it; where the short form must be unique (a session), six digits of a hash follow it."""
import collections
import hashlib
import os
import re
import time

from . import config, jobs, jobscan, jobtokens, tasks

CHAIN_MAX = 32              # reviews of reviews, resumes of resumes
META, OBS = "langfuse.trace.metadata.", "langfuse.observation.metadata."
# trace: 32 hex digits, None for a pane (each turn has its own); job: the job's span; labels: on every span; names: for the
# session's own OTEL_RESOURCE_ATTRIBUTES
Place = collections.namedtuple("Place", "trace job labels names")


def _hex(text, n):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:n]


def trace_id(what):
    return _hex(what, 32)


def span_id(what):
    return _hex(what, 16)


def short_id(name):
    """`t1224-231734-tokens-and-cost` -> `t1224-231734`: the rest of an id is its title, which may say anything."""
    m = re.match(r"t?\d{4,8}-\d{6}", name or "")
    return m.group(0) if m else ""


def unique(name):
    """Short, without the title, and still one name per id (two tasks of one second share `short_id`)."""
    return f"{short_id(name) or 'id'}-{_hex(name, 6)}"


def _word(v):
    """A name from ccbridge's own configuration as a label: no blanks, nothing long."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", os.path.basename(str(v or "").rstrip("/")))[:60]


def _repo(path):
    """A repository's folder name; a task's worktree is named after the task, and then only its short id."""
    name = _word(path)
    return short_id(name) or name


# --- the place of a job ----------------------------------------------------------------------------------------------
def _task(tid):
    d = tasks.Task(config.tasks_dir() / tid).data if tid and os.path.basename(tid) == tid else {}
    return d if isinstance(d, dict) else {}


def root_task(tid, data=None, read=_task):
    """The task whose trace the jobs of `tid` belong to -> (id, its data): a review's is the reviewed task's."""
    d, seen = read(tid) if data is None else data, {tid}
    while isinstance(d.get("review_of"), str) and d["review_of"] and d["review_of"] not in seen and len(seen) < CHAIN_MAX:
        tid = d["review_of"]
        seen.add(tid)
        d = read(tid)
    return tid, d


def _first_job(job, meta):
    """A job without a task: the first of its `resume` chain -> (its id, how many came before `job`)."""
    jid, n, seen = job.id, 0, {job.id}
    while meta.get("resume") and isinstance(meta.get("parent"), str) and n < CHAIN_MAX:
        par = meta["parent"]
        if os.path.basename(par) != par or par in ("", ".", "..") or par in seen:
            break
        seen.add(par)
        jid, n, meta = par, n + 1, jobs.Job(job.dir.parent / par).meta
    return jid, n


def of_job(job):
    meta = job.meta
    tid = meta.get("task") if isinstance(meta.get("task"), str) else ""
    if tid:
        from .runner import is_review_task
        own = _task(tid)
        root, d = root_task(tid, own)
        plan, trace, shown = str(d.get("plan") or ""), trace_id("task:" + root), short_id(root)
        role = "reviewer" if is_review_task(tid) else "builder"
        ids = [j for j in own.get("jobs") or [] if isinstance(j, str)]
        attempt = ids.index(job.id) + 1 if job.id in ids else len(ids) + 1
        arms = [f"{a.get('experiment')}.{a.get('arm')}" for a in own.get("ab_all") or [own.get("ab")]
                if isinstance(a, dict) and a.get("arm")]
    else:
        root, before = _first_job(job, meta)
        plan, trace, shown = "", trace_id("job:" + root), short_id(root)
        role, attempt, arms = "job", before + 1, []
    labels = {
        "langfuse.trace.name": shown or "job", "session.id": unique(plan or root),
        "langfuse.version": str(meta.get("instructions") or "")[:12],
        META + "task": shown if tid else "", META + "plan": short_id(plan), META + "repo": _repo(meta.get("repo") or meta.get("cwd")),
        OBS + "role": role, OBS + "job": unique(job.id), OBS + "job_task": short_id(tid), OBS + "attempt": attempt,
        OBS + "arm": _word(" ".join(arms)), OBS + "model": _model(meta.get("model")),
    }
    return Place(trace, span_id("job:" + job.id), {k: v for k, v in labels.items() if v},
                 {"task": short_id(tid), "plan": short_id(plan), "role": role})


def of_pane(label):
    """`label`: "<repo>:<pane>", "<repo>:eureka[:<owner>]" or "overview"."""
    role = "overview" if label == "overview" else "eureka" if ":eureka" in label else "orchestrator"
    repo = _word(label.split(":")[0]) if ":" in label else ""
    labels = {"langfuse.trace.name": role, META + "repo": repo, OBS + "role": role}
    return Place(None, None, {k: v for k, v in labels.items() if v}, {"role": role})


def _model(name):
    """The model asked for: an alias (`opus`) or a full name; "" = Claude Code's default."""
    from .otlp_spans import model_name
    return name if name in ("opus", "sonnet", "haiku", "fable") else model_name(name) if name else ""


# --- the job's end ---------------------------------------------------------------------------------------------------
def model_costs(job, usage):
    """{model: USD} of this job; the sum is the job's own cost as `jobtokens` stored it (`usd_own_by_session`: without what a
    resumed session had spent before). Claude Code's `modelUsage` only says how it is split."""
    own = usage.get("usd_own_by_session") or {}
    meta, shares = job.meta, {}
    prior = jobtokens._prior(job, meta)
    for path in jobtokens.files(job, meta):
        r = jobscan.scan(path)
        if r is None or not (r.msgs or r.result):
            continue
        sid = "sid:" + r.sid if r.sid else "file:" + path
        by = shares.setdefault(sid, {"total": {}, "priced": {}})
        if r.costs:                             # a running total: the last file's holds the earlier ones'
            before = prior[sid][2] if sid in prior else {}
            by["total"] = {m: max(0.0, c - before.get(m, 0.0)) for m, c in r.costs.items()}
        for msg in r.msgs.values():
            by["priced"][msg[1]] = by["priced"].get(msg[1], 0.0) + (jobscan.price(msg) or 0.0)
    out = {}
    for sid, usd in own.items():
        by = shares.get(sid) or {}
        split = next((s for s in (by.get("total"), by.get("priced")) if s and sum(s.values()) > 0), {"other": 1.0})
        whole = sum(split.values())
        for m, c in split.items():
            if c and usd:
                out[m] = out.get(m, 0.0) + usd * c / whole
    return out


def end_spans(place, job, status):
    """The job itself and its cost, as OTLP/JSON spans. The ids come from the job's id: sent twice, it is there once."""
    from .otlp_spans import items, model_name
    meta = job.meta
    result = job.result if isinstance(job.result, dict) else {}
    usage = jobtokens.clean(result.get("usage"))
    end = float(meta.get("ended_ts") or time.time())
    start = min(float(meta.get("started_ts") or end), end)

    def span(sid, name, begin, attrs, parent=None):
        s = {"traceId": place.trace, "spanId": sid, "name": name, "kind": 1, "startTimeUnixNano": str(int(begin * 1e9)),
             "endTimeUnixNano": str(int(end * 1e9)), "attributes": items({**place.labels, **attrs}), "status": {}}
        return dict(s, parentSpanId=parent) if parent else s

    out = [span(place.job, "job", start, {
        "langfuse.observation.type": "agent", "langfuse.observation.level": "ERROR" if status == "failed" else None,
        OBS + "status": _word(status), OBS + "claude_version": meta.get("claude_version"),
        OBS + "model_ran": model_name(meta["model_ran"]) if meta.get("model_ran") else None,
        OBS + "instructions": meta.get("instructions"), OBS + "tokens_total": usage["total"] if usage else None,
        OBS + "sessions": usage["sessions"] if usage else None})]
    by = {}
    for m, usd in (model_costs(job, usage) if usage else {}).items():       # names that may not pass are one entry
        by[model_name(m)] = by.get(model_name(m), 0.0) + usd
    for m, usd in sorted(by.items()):
        # a "span", not a "generation": it is no model step, and must not be counted as one
        out.append(span(span_id(f"cost:{job.id}:{m}"), "cost", end, {
            "langfuse.observation.type": "span", "langfuse.observation.model.name": m,
            "langfuse.observation.cost_details": '{"total": %.6f}' % usd}, place.job))
    return out


# --- the board's link ------------------------------------------------------------------------------------------------
def annotate(cfg, runs, read):
    """`trace`: the address of a run's trace, only when Langfuse has taken something of it. `runs`: [(the board's run,
    task id, its task.json)]; `read(path)`: the board's cached reader. A job without the key `traced` never started or
    ran without traces: it says nothing about the jobs before it, so all are looked at, the newest first."""
    base, tasks_dir, jobs_dir = cfg["traces_page_url"].rstrip("/"), str(config.tasks_dir()), str(config.jobs_dir())
    on = tasks.on()

    def task(tid):
        if os.path.basename(tid) != tid:
            return {}
        d = _task(tid) if on else read(os.path.join(tasks_dir, tid, "task.json"))
        return d if isinstance(d, dict) else {}
    for run, tid, data in runs:
        for jid in reversed([j for j in data.get("jobs") or [] if isinstance(j, str)]):
            m = jobs.Job(os.path.join(jobs_dir, jid)).meta if on else read(os.path.join(jobs_dir, jid, "meta.json"))
            traced = (m or {}).get("traced")
            if traced in ("yes", "text"):
                run["trace"] = f"{base}/traces/{trace_id('task:' + root_task(tid, data, task)[0])}"
                break
