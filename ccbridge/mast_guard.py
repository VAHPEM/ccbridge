# -*- coding: utf-8 -*-
"""What ccbridge checks each time it looks at a --mast run (`digest`, `result`, `questions`, `problems`, finish):
pol-rev3 F4. The sandbox makes <run>/mast and the wiring files read-only for the worker's Bash, and Edit deny rules
cover the file tools; these checks say so when something changed anyway (another process, a hole in the boundary):

  policy  the sha256 of <run>/mast/policy.toml recorded when ccbridge wrote it (`mast_wiring.policy_sha256`); every
          start / continue refuses a changed copy (`mast.wire`), every look flags it
  stores  the taint stores seen (name -> size) at every look, kept as a high-water mark in `mast_stores`
          (task.json / a bare job's meta); a store gone or smaller than seen before gives
          `[mast] NOT MARKED: taint store(s) missing or shrunk since …` (never "nothing fingerprinted yet")
  wiring  every recorded part (`mast_wiring.parts`) must still be in its file (.mcp.json / settings.local.json)."""
import glob
import json
import os
import time

from . import mast


def context(job):
    """-> {"data", "update", "project"} of the record holder: the job's task, else the bare job itself."""
    m = getattr(job, "meta", None) or {}
    if not m.get("mast") and m.get("task"):
        try:
            from . import tasks
            t = tasks.resolve(m["task"])
            return {"data": t.data, "update": t.update, "project": t.data.get("workdir")}
        except Exception:     # a task removed since: the job alone decides
            pass
    return {"data": m, "update": getattr(job, "update", None), "project": m.get("cwd")}


def task_context(task):
    return {"data": task.data, "update": getattr(task, "update", None), "project": task.data.get("workdir")}


def seen_stores(mdir):
    out = {}
    for p in glob.glob(os.path.join(glob.escape(mdir), "audit", "*.taint")) if mdir else []:
        try:
            out[os.path.basename(p)] = os.path.getsize(p)
        except OSError:
            continue
    return out


def check_stores(ctx, mdir):
    """-> a `[mast] NOT MARKED: ...` line when a store seen before is gone or smaller, else None. Records what it
    saw (sizes only ever grow in the record, so a deletion stays flagged at every later look)."""
    data, seen = ctx.get("data") or {}, seen_stores(mdir)
    prev = data.get("mast_stores") or {}
    sizes = dict(prev.get("sizes") or {})
    gone = sorted(n for n in sizes if n not in seen)
    small = sorted(n for n in sizes if n in seen and seen[n] < sizes[n])
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    new = {"sizes": {n: max(seen.get(n, 0), sizes.get(n, 0)) for n in set(sizes) | set(seen)},
           "count": max(len(seen), int(prev.get("count") or 0)),
           "at": prev.get("at") if (gone or small) else stamp,
           "flagged": prev.get("flagged") or (stamp if (gone or small) else None)}
    if ctx.get("update") and new != prev:
        try:
            ctx["update"](mast_stores=new)
        except Exception:     # a read-only look must not fail because the record could not be written
            pass
    if not (gone or small):
        return None
    what = []
    if gone:
        what.append(f"missing {', '.join(gone[:5])}" + (f" (+{len(gone) - 5})" if len(gone) > 5 else ""))
    if small:
        what.append("shrunk " + ", ".join(f"{n} ({sizes[n]} -> {seen[n]} bytes)" for n in small[:5]))
    return (f"[mast] NOT MARKED: taint store(s) missing or shrunk since {prev.get('at') or 'the last look'}: "
            f"{'; '.join(what)} (sample text fingerprinted there cannot be marked; {len(seen)} store(s) left)")


def check_policy(ctx, mdir):
    want = ((ctx.get("data") or {}).get("mast_wiring") or {}).get("policy_sha256")
    if not want or not mdir:
        return None
    copy = os.path.join(mdir, "policy.toml")
    if not os.path.exists(copy):
        return f"[mast] WARNING: the policy copy {copy} is gone since ccbridge wrote it"
    if mast.sha256(copy) != want:
        return f"[mast] WARNING: the policy copy {copy} changed since ccbridge wrote it (sha256 {want[:12]}…)"
    return None


def drift(project, record):
    """-> the recorded parts no longer in their files, as text ("file keys value")."""
    out, cache = [], {}
    for p in (record or {}).get("parts") or []:
        rel = p["file"]
        if rel not in cache:
            try:
                with open(os.path.join(project, rel), encoding="utf-8") as fh:
                    cache[rel] = json.load(fh)
            except (OSError, ValueError):
                cache[rel] = None
        cur = cache[rel]
        for k in p["keys"]:
            cur = cur.get(k) if isinstance(cur, dict) else None
        ok = (value_in(cur, p["value"]) if p["kind"] == "item" else
              cur == p["value"] and type(cur) is type(p["value"]))
        if not ok:
            out.append(f"{rel} {'.'.join(p['keys'])}" + ("" if p["kind"] == "key" else f" {p['value']}"))
    return out


def value_in(lst, value):
    return isinstance(lst, list) and any(x == value and type(x) is type(value) for x in lst)


def check_wiring(ctx):
    data = ctx.get("data") or {}
    rec, project = data.get("mast_wiring"), ctx.get("project")
    if not rec or not project:
        return None
    gone = drift(project, rec)
    if not gone:
        return None
    return (f"[mast] WARNING: the Mast wiring changed since ccbridge wrote it ({len(gone)} part(s) missing): "
            + ", ".join(gone[:5]) + (" …" if len(gone) > 5 else ""))


def problems(ctx, mdir):
    """-> (the store line or None, [policy / wiring warnings])."""
    return check_stores(ctx, mdir), [x for x in (check_policy(ctx, mdir), check_wiring(ctx)) if x]


# --- a bare job's wiring (pol-rev3 F9): a bare `beacon --mast` job has no teardown ----------------------------
def strip_job(job, why):
    """Strip a bare job's recorded Mast wiring from its cwd and forget the record. -> lines."""
    rec, cwd = job.meta.get("mast_wiring"), job.meta.get("cwd")
    if not rec or not cwd:
        return []
    try:
        lines = mast.strip(cwd, rec) if os.path.isdir(cwd) else []
    except (mast.MastError, OSError) as e:
        return [f"mast: job {job.id}: wiring NOT stripped ({why}): {e}"]
    job.update(mast_wiring=None)
    return [f"mast: job {job.id}: its wiring stripped from {cwd} ({why})"] + lines


def ended_bare(cwd=None, exclude=None):
    """Ended bare jobs (no task) that still hold a Mast wiring record, in `cwd` (None: anywhere)."""
    from . import jobs
    want = os.path.realpath(cwd) if cwd else None
    out = []
    for j in jobs.all_jobs():
        m = j.meta
        if j.id == exclude or m.get("task") or not m.get("mast_wiring"):
            continue
        if want and os.path.realpath(m.get("cwd") or "") != want:
            continue
        if j.status(m) not in jobs.ACTIVE:
            out.append(j)
    return out


def take_over(cwd, exclude=None):
    """Before a --mast start in `cwd`: ccbridge's own earlier entries, left by ended bare jobs, are stripped (the
    new start writes its own); a `mast` server no record holds stays foreign and `mast.apply` refuses it."""
    lines = []
    for j in ended_bare(cwd, exclude):
        lines += strip_job(j, "an earlier bare --mast job; this start takes its place")
    return lines


def direct_denied_warning(cwd):
    """A plain --allow-labhand start: a warning when the directory's settings still deny mcp__labhand (a deny
    beats setup-project's allow: the worker would get no lab tools)."""
    try:
        with open(os.path.join(cwd, mast.SETTINGS), encoding="utf-8") as fh:
            deny = ((json.load(fh).get("permissions") or {}).get("deny")) or []
    except (OSError, ValueError, AttributeError):
        return None
    if isinstance(deny, list) and mast.DIRECT in deny:
        return (f"WARNING: {mast.SETTINGS} in {cwd} denies {mast.DIRECT} (left by a --mast start?): the worker gets no "
                "direct lab tools; `ccbridge cleanup` strips an ended bare --mast job's wiring, or start with --mast")
    return None
