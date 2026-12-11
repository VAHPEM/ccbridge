# -*- coding: utf-8 -*-
"""Stop all / Restart all's parts (`stopall`): what runs now, how each kind stops, what Restart all starts and how.

Items: a job {"job", "task"}; a pane {"repo", "pane", "key", "mid", "armed"} (Claude Code 1-6 and Eureka 7 /
`e:<owner>`: found by their pane dir's started.json, trusted only when `pane_path(key, pane)` is that dir); a merge
batch {"repo", "batch", "name"}; a VM its UTM name. Plan entries are dicts; `_c` (a lost job's recover candidate) and
`boot` (a recorded pane, not Stop all's) never reach the state file or a caller (`public`). Standard library only."""
import json
import os
import shutil
import signal
import subprocess
import threading
import time

from . import config

UTMCTL_APP = "/Applications/UTM.app/Contents/MacOS/utmctl"
VM_WAIT_S, VM_POLL_S, UTM_TIMEOUT, RUNNER_WAIT_S = 60.0, 2.0, 30.0, 20.0
NOTE = "Restart all: resumed after Stop all"
TRIGGER = "Restart all"
BARE_PROMPT = "ccbridge's Stop all stopped this job and Restart all started it again; go on where you stopped."
_now, _sleep = time.time, time.sleep


def _json(p):
    try:
        with open(p, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def public(kind, x, keep=False):
    """The contract's shape of an item (`keep`: the state file's, with what Restart all needs)."""
    if kind == "vms":
        return x if isinstance(x, str) else x["name"]
    fields = {"jobs": ("job", "task"), "panes": ("repo", "pane") + (("key", "mid", "armed") if keep else ()),
              "merge": ("repo", "batch") + (("name",) if keep else ())}[kind]
    return {k: x.get(k) for k in fields}


def label(kind, x):
    if kind == "vms":
        return f"VM {public(kind, x)}"
    if kind == "jobs":
        return f"job {x['job']}" + (f" (task {x['task']})" if x.get("task") else "")
    if kind == "panes":
        return f"{x['repo']} pane {x['pane']}"
    return f"merge queue {x.get('name')}" + (f" batch {x['batch']}" if x.get("batch") else "")


# --- jobs ---------------------------------------------------------------------------------------------------------
def live_jobs():
    from . import jobs
    return [{"job": j.id, "task": j.meta.get("task")} for j in jobs.active_jobs()]


def stop_job(x):
    """Like `ccbridge stop`: the job's tree, its state `stopped`; the worktree and the Claude session stay."""
    from . import jobs
    j = jobs.Job(config.jobs_dir() / x["job"])
    if j.status() not in jobs.ACTIVE:
        return None
    jobs.stop(j)
    return x


def start_job(x, cfg, by, when):
    from . import jobs, orch_trigger, orchestrator, recover_jobs, tasks
    if x.get("_c") is not None:                 # a job a restart lost: recover's own claim and continue
        c = x["_c"]
        res = recover_jobs.health_wait(c, cfg) or (recover_jobs.resume_task(c, cfg, x["bt"]) if c["kind"] == "task"
                                                    else recover_jobs.resume_bare(c, cfg, x["bt"]))
        return ("started" if res.startswith(("resumed", "queued")) else "skipped"), f"recover: {res}"
    if x.get("task"):
        t = tasks.resolve(x["task"])
        lj = t.last_job
        if lj is not None and lj.id != x["job"]:
            return "skipped", f"task {t.id} has run job {lj.id} since"
        if t.status() in tasks.FINAL or t.status() == "running":
            return "skipped", f"task {t.id} is {t.status()}"
        with orch_trigger.given(TRIGGER, by=str(by), job=x["job"]):
            job, lines = orchestrator.continue_task(t, cfg, note=NOTE, window=False)
        return "started", (f"job {job.id}" if job is not None else "; ".join(lines))
    j = jobs.Job(config.jobs_dir() / x["job"])
    if j.meta.get("kind") != "claude" or not j.meta.get("session_id"):
        return "skipped", f"job {j.id} ({j.meta.get('kind')}) has no session to resume: start it again by hand"
    return _resume_bare(j)


def _resume_bare(j):
    import argparse
    import contextlib
    import io
    from . import cli_jobs, jobs
    ns = argparse.Namespace(job=j.id, prompt=BARE_PROMPT, brief=None, title=None, permission_mode=None, model=None,
                            max_budget_usd=None, no_contract=False, no_window=True, wait=None)
    with contextlib.redirect_stdout(io.StringIO()):
        cli_jobs.cmd_resume(ns)
    new = [n for n in jobs.all_jobs() if n.meta.get("parent") == j.id]
    return ("started", f"job {new[-1].id}") if new else ("failed", "no job started")


def lost_jobs():
    """[plan entries] of the jobs a Mac restart lost (`recover_jobs.collect`), with their candidates."""
    from . import bootinfo, recover_jobs
    bt = bootinfo.boot_ts()
    if bt is None:
        return []
    cands, _done = recover_jobs.collect(bt)
    return [{"job": c["job"].id, "task": c["key"] if c["kind"] == "task" else None, "_c": c, "bt": bt}
            for c in cands]


# --- panes --------------------------------------------------------------------------------------------------------
def _pane_ok(pane):
    from . import eureka_ids
    return (type(pane) is int and 1 <= pane <= 7) or (eureka_ids.kind(pane) == "eureka" and eureka_ids.valid(pane))


def pane_runs(e, unknown=True):
    """True when the pane {key, pane} has a host that runs now, or `ps` cannot tell (-> `unknown`)."""
    from . import termsess
    try:
        d = termsess.pane_path(e["key"], e["pane"])
        st = termsess.read_state(d)
        lives = termsess._lives(termsess._host(st), d) if st else False
        return lives is True or (lives is None and unknown)
    except (KeyError, TypeError, ValueError, OSError):
        return False


def live_panes():
    """Every Claude Code / Eureka pane whose host runs or whose `ps` could not tell (its stop decides)."""
    from . import termsess
    out = []
    for d in sorted(termsess.term_dir().iterdir()):
        doc = _json(d / "started.json")
        key, repo, pane = doc.get("key"), doc.get("repo"), doc.get("pane")
        if not (isinstance(key, str) and isinstance(repo, str) and _pane_ok(pane)):
            continue
        try:
            if termsess.pane_path(key, pane).name != d.name:     # written by the pane's own processes: not trusted
                continue
        except (ValueError, TypeError):
            continue
        st = termsess.read_state(d)
        if st and termsess._lives(termsess._host(st), d) is not False:
            out.append({"repo": repo, "pane": pane, "key": key})
    return out


def own_pane_dir():
    """The pane dir whose live host is an ancestor of this process (`stop-all` typed in a pane), or None."""
    from . import orch_base, proctree
    hosts = orch_base._known_pane_hosts()
    table = (proctree.ps_table() or {}) if hosts else {}
    pid, seen = os.getpid(), set()
    while pid in table and pid > 1 and pid not in seen:
        seen.add(pid)
        if pid in hosts:
            return str(hosts[pid][0])
        pid = table[pid][0]
    return None


def stop_pane(x, own=None):
    """Like the page's Stop (`termsess.stop`, whole tree) but the pane stays in the intended record and its session
    id stays: Stop all is no deliberate removal. Notes first whether it was mid-turn and whether its watch was armed.
    The caller's own pane (`own`: its dir) is only noted (`own`: True): `stop_all` stops it last, its state written."""
    from . import termrestart, termsess
    d = termsess.pane_path(x["key"], x["pane"])
    act = termrestart._json(d / "activity.json")
    mid = bool(act) and bool(termrestart._turn(act))
    armed = termrestart.note_watch(d, x["pane"])
    if own is not None and str(d) == own:
        return dict(x, mid=mid, armed=armed, own=True)
    termsess.stop(x["key"], x["pane"])
    return dict(x, mid=mid, armed=armed)


def stop_own(x):
    """The caller's own pane, last (this process ends with it)."""
    from . import termsess
    termsess.stop(x["key"], x["pane"])


def first_message(pane, when, armed, mid, asked=None):
    """The boot restore's first message (`termrestore.first_message`), for Stop all: fixed text + ISO time only."""
    from . import termrestart
    extra = " It was in the middle of a turn when Stop all stopped it." if mid else ""
    if armed:
        return termrestart.rearm(pane, f"Restart all at {when}, after Stop all", asked) + extra
    if mid:
        return (f"[ccbridge] Stop all stopped this pane; Restart all at {when} started it again with the same "
                f"conversation.{extra} Continue where you were.")
    return None


def start_pane(x, cfg, by, when):
    from . import termrestart, termsess
    key, repo, pane = x["key"], x["repo"], x["pane"]
    if not os.path.isdir(repo):
        return "skipped", "its folder is gone"
    d = termsess.pane_path(key, pane)
    lives = termsess._lives(termsess._host(termsess.read_state(d)), d)
    if lives is not False:
        return "skipped", "already running" if lives else "ps could not tell whether its host runs"
    if x.get("boot"):                          # a recorded pane the boot did not bring back: the boot restore's way
        from . import bootinfo, termrestore
        item = {"key": key, "repo": repo, "pane": pane, "watch": bool(x.get("watch"))}
        return termrestore.start_pane(cfg, item, bootinfo.boot_ts() or _now())
    asked = termrestart._asked(d)
    eureka = termsess.kind(pane) == "eureka"
    note = first_message(pane, when, eureka or x.get("armed") or (d / termrestart.REARM).exists(), x.get("mid"),
                         asked)
    spec = dict({"mode": "resume"}, **({"message": note} if note else {}))
    sep = termrestart._sep("Restart all", "same conversation")
    if eureka:                                 # its open path's guard: never into a checkout with worker wiring
        from . import eureka_pane
        with eureka_pane.guard_lock():
            why = eureka_pane.wait_reason(repo)
            if why is not None:
                return "skipped", f"Eureka pane waits: {eureka_pane.mark_waiting(repo, why)}"[:300]
            got = termsess.start(key, repo, pane, prelude=termsess.replay(key, pane) + sep, restart=spec, asked=asked)
            eureka_pane.clear_waiting(repo)
    else:
        got = termsess.start(key, repo, pane, prelude=termsess.replay(key, pane) + sep, restart=spec, asked=asked)
    termrestart.log({"at": _now(), "repo": repo, "pane": pane, "reason": "Restart all", "mode": "resume",
                     "context_tokens": None, "result": got})
    return ("started" if got == "running" else "failed"), f"resume: {got}"


def waiting(d):
    """Panes not running that Restart all (or the boot restore) would start: Stop all's and the intended record's
    (a pane never started, a gone folder, a running one or one `ps` cannot tell: not listed)."""
    from . import termrecord, termsess
    mine = {(p.get("key"), str(p.get("pane"))) for p in d["stopped"]["panes"]}
    boot = _boot_whys()
    out, seen = [], set()
    for e in list(d["stopped"]["panes"]) + list(termrecord.read_record().values()):
        k = (e.get("key"), str(e.get("pane")))
        if k in seen or not isinstance(e.get("repo"), str) or not os.path.isdir(e["repo"]):
            continue
        seen.add(k)
        if not termsess.read_state(termsess.pane_path(e["key"], e["pane"])) or pane_runs(e):
            continue
        why = "stopped by Stop all" if k in mine else boot.get((e["repo"], e["pane"])) or "not running"
        out.append({"repo": e["repo"], "pane": e["pane"], "key": e["key"], "why": why, "watch": e.get("watch"),
                    "boot": k not in mine})
    return out


def _boot_whys():
    try:
        from . import termrestore
        q = termrestore.status().get("queue") or []
    except Exception:  # noqa: BLE001 - bootinfo unavailable or unreadable: no boot reasons
        return {}
    return {(x.get("repo"), x.get("pane")): f"boot restore: {x.get('state')}" + (f" ({x['why']})" if x.get("why")
                                                                               else "") for x in q}


# --- the merge queue ----------------------------------------------------------------------------------------------
def live_merge():
    from . import mergeq
    out = []
    for name in mergeq.names():
        r = mergeq.read(name).get("running")
        if r and not r.get("ff"):                  # fast-forwarded: main moved already, its recovery finishes it
            es = r.get("entries") or [{}]
            out.append({"repo": es[0].get("repo"), "batch": r.get("id"), "name": name})
    return out


def stop_merge(x):
    """Kill the running batch's suite tree; its runner sees the lock (`stopall.halting`), puts the batch back at the
    queue's front and exits. No runner: put back here. Main is never touched."""
    from . import mergeq, mergeq_run
    from . import mergeq_patch as mp
    name = x["name"]
    st = mergeq.read(name)
    r = st.get("running")
    if not r or r.get("id") != x["batch"] or r.get("ff"):
        return None
    if mergeq.runner_alive(st):
        end = _now() + RUNNER_WAIT_S
        while _now() < end and mergeq.runner_alive(mergeq.read(name)):
            mp.kill_suite(mergeq.qdir(name) / "wt")     # each look: a suite started just before the lock too
            _sleep(0.5)
        if mergeq.runner_alive(mergeq.read(name)):
            raise RuntimeError("its runner is still in a step (prepare / merge); it puts the batch back at the "
                               "queue's front and exits at its next check")
        return x
    mergeq_run.requeue_front(name, mergeq.in_batch(st))
    mergeq.update(name, lambda s: s.update(running=None) if (s.get("running") or {}).get("id") == x["batch"] else None)
    return x


def merge_plan(d):
    from . import mergeq
    repos = {m.get("name"): m.get("repo") for m in d["stopped"]["merge"]}
    names = list(repos) + [n for n in mergeq.names() if mergeq.needs_runner(mergeq.read(n))]
    return [{"name": n, "repo": repos.get(n), "batch": None} for n in dict.fromkeys(x for x in names if x)]


def start_merge(x, cfg, by, when):
    from . import mergeq
    if not mergeq.needs_runner(mergeq.read(x["name"])):
        return "skipped", "its queue is empty"
    lines = mergeq.ensure_runner(x["name"])
    return ("started", "; ".join(lines)) if lines else ("skipped", "a runner runs already")


# --- UTM VMs ------------------------------------------------------------------------------------------------------
def utmctl(cfg):
    return cfg.get("utmctl") or shutil.which("utmctl") or (UTMCTL_APP if os.path.exists(UTMCTL_APP) else None)


def _utm(cfg, *args):
    """-> (exit code, output); (None, why) when it did not run."""
    exe = utmctl(cfg)
    if not exe:
        return None, "utmctl not found"
    try:
        p = subprocess.run([exe, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=UTM_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{type(e).__name__}: {e}"
    return p.returncode, " ".join((p.stdout + " " + p.stderr).split())


def live_vms(cfg):
    """Names of the VMs `utmctl list` shows started; [] without UTM. OSError when the list failed."""
    if not cfg.get("stop_all_vms", True) or not utmctl(cfg):
        return []
    exe = utmctl(cfg)
    try:
        p = subprocess.run([exe, "list"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=UTM_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OSError(f"utmctl list: {type(e).__name__}: {e}")
    if p.returncode != 0 or "Error" in p.stderr:
        raise OSError(f"utmctl list failed (exit {p.returncode}): {' '.join(p.stderr.split())[:200]}")
    out = []
    for ln in p.stdout.splitlines():
        cols = ln.split(None, 2)
        if len(cols) == 3 and cols[1] == "started":
            out.append(cols[2].strip())
    return out


def stop_vm(name, cfg):
    """A clean shutdown request, up to VM_WAIT_S for it, then a forced stop."""
    rc, out = _utm(cfg, "stop", name, "--request")
    if rc == 0:
        end = _now() + VM_WAIT_S
        while _now() < end:
            if _utm(cfg, "status", name)[1].strip() == "stopped":
                return name
            _sleep(VM_POLL_S)
    rc, out2 = _utm(cfg, "stop", name, "--force")
    if rc != 0:
        raise OSError(f"shutdown request: {out}; forced stop failed: {out2}"[:300])
    return name


def start_vm(x, cfg, by, when):
    name = public("vms", x)
    if _utm(cfg, "status", name)[1].strip() == "started":
        return "skipped", "already started"
    rc, out = _utm(cfg, "start", name)
    return ("started", out) if rc == 0 else ("failed", f"utmctl start: {out}"[:300])


# --- the contract `stopall` uses ----------------------------------------------------------------------------------
def find(cfg, only=None):
    """-> ({kind: [items running now]}, errors)."""
    found, errors = {"jobs": [], "panes": [], "merge": [], "vms": []}, []
    looks = {"jobs": live_jobs, "panes": live_panes, "merge": live_merge, "vms": lambda: live_vms(cfg)}
    for kind, fn in looks.items():
        if only and kind != only:
            continue
        try:
            found[kind] = fn()
        except Exception as e:  # noqa: BLE001 - one kind failing to look never keeps the others running
            errors.append(f"{kind}: could not look: {type(e).__name__}: {e}"[:300])
    return found, errors


def stop_everything(cfg, only=None):
    """Stop what `find` lists, every item in a thread of its own. -> ({kind: [items stopped]}, errors)."""
    found, errors = find(cfg, only)
    got = {k: [] for k in found}
    try:
        own = own_pane_dir() if found["panes"] else None
    except Exception:  # noqa: BLE001 - not known: every pane stops at once, as before
        own = None
    stops = {"jobs": stop_job, "panes": lambda x: stop_pane(x, own), "merge": stop_merge, "vms": lambda n: stop_vm(n, cfg)}

    def one(kind, x):
        try:
            r = stops[kind](x)
            if r is not None:
                got[kind].append(r)
        except Exception as e:  # noqa: BLE001 - recorded, never aborts the others
            errors.append(f"{label(kind, x)}: {type(e).__name__}: {e}"[:300])
    ths = [threading.Thread(target=one, args=(k, x), daemon=True) for k in found for x in found[k]]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    return got, errors


def plan(d, cfg):
    """-> ([(kind, entry)] in Restart all's order, errors): the VMs, panes, jobs Stop all stopped, the merge runners
    with work, then recorded panes not running and the jobs a restart lost."""
    out, errors = [], []
    out += [("vms", {"name": public("vms", v)}) for v in d["stopped"]["vms"]]
    out += [("panes", dict(p)) for p in d["stopped"]["panes"]]
    out += [("jobs", dict(j)) for j in d["stopped"]["jobs"]]
    for kind, fn in (("merge", lambda: merge_plan(d)), ("panes", lambda: [w for w in waiting(d) if w["boot"]]),
                     ("jobs", lost_jobs)):
        try:
            out += [(kind, x) for x in fn()]
        except Exception as e:  # noqa: BLE001 - what could be read still restarts
            errors.append(f"{kind}: could not look: {type(e).__name__}: {e}"[:300])
    return out, errors


def start(kind, x, cfg, by, when):
    """-> ("started" | "skipped" | "failed", why)."""
    return {"jobs": start_job, "panes": start_pane, "merge": start_merge, "vms": start_vm}[kind](x, cfg, by, when)
