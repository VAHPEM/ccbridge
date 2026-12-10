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
    if m.get("task"):         # a task job's meta mast only mirrors task.json (G-9 T29)
        try:
            from ccbridge import tasks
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
    """The policy copy and (--repo-test) the gate plugin copy against their recorded sha256 -> a warning or None."""
    rec = (ctx.get("data") or {}).get("mast_wiring") or {}
    if not mdir:
        return None
    for what, copy, want in (("policy copy", os.path.join(mdir, "policy.toml"), rec.get("policy_sha256")),
                             ("gate plugin copy", os.path.join(mdir, "plugin", "ccb_repotest.py"),
                              rec.get("plugin_sha256"))):
        if not want:
            continue
        if not os.path.exists(copy):
            return f"[mast] WARNING: the {what} {copy} is gone since ccbridge wrote it"
        if mast.sha256(copy) != want:
            return f"[mast] WARNING: the {what} {copy} changed since ccbridge wrote it (sha256 {want[:12]}…)"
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
    gone, changed = drift(project, rec), changes(project, rec)
    if not gone and not changed:
        return None
    what = ([f"{len(gone)} part(s) missing: " + ", ".join(gone[:5]) + (" …" if len(gone) > 5 else "")] if gone
            else []) + ([f"{len(changed)} change(s) to the files as written: " + ", ".join(changed[:6])
                         + (" …" if len(changed) > 6 else "")] if changed else [])
    return "[mast] WARNING: the Mast wiring changed since ccbridge wrote it (" + "; ".join(what) + ")"


# --- the whole wiring files (pol-rev5 F5): an addition (excludedCommands, allowRead, an allow rule, a server, a
# hook, enabled=false) is a change too, not only a recorded part that went missing --------------------------------
WATCHED = (mast.MCP, mast.SETTINGS, os.path.join(".claude", "settings.json"))
USER = os.path.join("~", ".claude", "settings.json")
USER_KEYS = ("sandbox", "permissions", "hooks", "mcpServers", "enabledMcpjsonServers", "enableAllProjectMcpServers",
             "disableAllHooks")


def _load(path):
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return "(unreadable)"


def snapshot(project):
    """-> {file: parsed JSON or None}: the project's wiring files and the boundary keys of the user settings."""
    out = {rel: _load(os.path.join(project, rel)) for rel in WATCHED}
    user = _load(USER)
    out[USER] = {k: user[k] for k in USER_KEYS if k in user} if isinstance(user, dict) else user
    return out


def _diff(a, b, path, out):
    if a is None and isinstance(b, dict) or b is None and isinstance(a, dict):     # a file created / removed
        a, b = a or {}, b or {}
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a) + [k for k in b if k not in a]:
            if k not in b:
                out.append(f"{path}{k} removed")
            elif k not in a:
                out.append(f"{path}{k} added: {json.dumps(b[k])[:80]}")
            else:
                _diff(a[k], b[k], f"{path}{k}.", out)
    elif isinstance(a, list) and isinstance(b, list):
        out += [f"{path.rstrip('.')} + {json.dumps(x)[:80]}" for x in b if x not in a]
        out += [f"{path.rstrip('.')} - {json.dumps(x)[:80]}" for x in a if x not in b]
    elif a != b or type(a) is not type(b):
        out.append(f"{path.rstrip('.') or 'file'} = {json.dumps(b)[:80]} (was {json.dumps(a)[:40]})")


def changes(project, rec):
    """-> each difference between the wiring files now and as ccbridge wrote them (`expect`), "file what"."""
    want = (rec or {}).get("expect")
    if not isinstance(want, dict):
        return []
    now, out = snapshot(project), []
    for f in want:
        diffs = []
        _diff(want[f], now.get(f), "", diffs)
        out += [f"{f} {d}" for d in diffs]
    return out


def check_source(info, record):
    """pol-rev5 F3: the SOURCE policy's sha256 against the one approved at `task new` (task.json `mast`) or recorded
    at the first start; a change is refused until `ccbridge task continue TASK --accept-policy`. -> its sha256."""
    now = mast.sha256(info["policy"])
    want = (record or {}).get("source_sha256") or info.get("source_sha256")
    if want and now != want:
        raise mast.MastError(f"the source policy {info['policy']} changed since it was approved (sha256 {want[:12]}… "
                             f"-> {now[:12]}…): read it, then `ccbridge task continue TASK --accept-policy` to "
                             "approve it (pol-rev5 F3)")
    return now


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
    from ccbridge import jobs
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
