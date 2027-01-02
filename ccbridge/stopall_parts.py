# -*- coding: utf-8 -*-
"""Stop all / Restart all's parts (`stopall`): what runs now, how each kind stops, what Restart all starts and how.

Items: a job {"job", "task"}; a pane {"repo", "pane", "key", "mid", "armed"} (Claude Code 1-6 and Eureka 7 /
`e:<owner>`: found by their pane dir's started.json, trusted only when `pane_path(key, pane)` is that dir); a merge
batch {"repo", "batch", "name"}; background work a `stopall_bg` item. Plan entries are dicts;
`_c` (a lost job's recover candidate) and `boot` (a recorded pane, not Stop all's) never reach the state file or a
caller (`public`). Standard library only."""
import json
import os
import threading
import time

from . import brake_people, config, stopall_items
from .store import StoreError

RUNNER_WAIT_S = 20.0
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
    if kind == "bg":                                   # `reqbg_stopall`: stopall_bg's items and the REQ runs
        from . import reqbg_stopall
        return reqbg_stopall.public(x, keep)
    fields = {"jobs": ("job", "task"), "panes": ("repo", "pane") + (("key", "mid", "armed") if keep else ()),
              "merge": ("repo", "batch") + (("name",) if keep else ())}[kind]
    out = {k: x.get(k) for k in fields}
    if kind == "panes" and not keep:                   # an Eureka pane's name for the dialogs (never in the state file)
        out.update(display(x))
    if kind == "merge" and "queued" in x:              # a runner Restart all would start: its queue, how much waits
        out.update(queue=x.get("name"), queued=x["queued"])
    return out


def display(x):
    """{"display": the Eureka pane's name} (`eureka_names.pane_name`) of an Eureka pane item, else {}; never raises.
    Not "name": `stopall._ident` reads that one (a merge queue's)."""
    from . import eureka_ids
    pane, repo = x.get("pane"), x.get("repo")
    if not isinstance(repo, str) or not repo or not (pane == 7 or eureka_ids.is_owned(pane)):
        return {}
    try:
        from . import eureka_names
        got = eureka_names.pane_name(repo, pane)
    except Exception:  # noqa: BLE001 - the dialog then words it itself
        return {}
    return {"display": got} if got else {}


def label(kind, x):
    if kind == "bg":
        from . import reqbg_stopall
        return reqbg_stopall.label(x)
    if kind == "jobs":
        return f"job {x['job']}" + (f" (task {x['task']})" if x.get("task") else "")
    if kind == "panes":
        return display(x).get("display") or f"{x['repo']} pane {x['pane']}"
    if "queued" in x:
        return f"the merge runner of queue {x.get('name')} ({x['queued']} queued)"
    return f"merge queue {x.get('name')}" + (f" batch {x['batch']}" if x.get("batch") else "")


# --- jobs ---------------------------------------------------------------------------------------------------------
def live_jobs():
    from . import jobbrake
    return jobbrake.listed()


def stop_job(x):
    """Like `ccbridge stop`: the job's tree, its state `stopped`; the worktree and the Claude session stay."""
    from . import jobbrake, jobs, jobstop, jobtokens, orch_base, pause
    j = jobs.Job(config.jobs_dir() / x["job"])
    try:
        if j.status() not in jobs.ACTIVE:
            return None
        jobs.stop(j)
    except jobstop.Blind:                       # not the store: nobody can look, so no other way either
        raise
    except orch_base.OperationFailed as e:      # the store's server is away, maybe since a moment
        return jobbrake.instead(j, x, e)
    jobtokens.mark_cut(j, pause.cut_by())       # a REQ's budget does not count the session it cut
    return x


def start_job(x, cfg, by, when):
    from . import jobbrake, jobs, jobtokens, orch_trigger, orchestrator, recover_jobs, tasks
    jobtokens.mark_cut(jobs.Job(config.jobs_dir() / x["job"]), by="Restart all", bt=x.get("bt"))   # unless noted already
    if x.get("_c") is not None:                 # a job a restart lost: recover's own claim and continue
        c = x["_c"]
        res = recover_jobs.health_wait(c, cfg) or (recover_jobs.resume_task(c, cfg, x["bt"]) if c["kind"] == "task"
                                                    else recover_jobs.resume_bare(c, cfg, x["bt"]))
        return ("started" if res.startswith(("resumed", "queued")) else "skipped"), f"recover: {res}"
    x, why = jobbrake.item(x)
    if why:
        return "skipped", why
    j = jobs.Job(config.jobs_dir() / x["job"])
    if (st := j.status()) in jobs.ACTIVE or st == "done" and not j.stop_asked:      # listed, and its stop never came to it
        return "skipped", f"job {j.id} " + ("still runs" if st != "done" else "had ended by itself")
    if x.get("task"):
        t = tasks.resolve(x["task"])
        lj = t.last_job
        if lj is not None and lj.id != x["job"]:
            return "skipped", f"task {t.id} has run job {lj.id} since"
        if t.status() in tasks.FINAL or t.status() == "running":
            return "skipped", f"task {t.id} is {t.status()}"
        with orch_trigger.given(x.get("trigger") or TRIGGER, by=str(by), job=x["job"]):
            job, lines = orchestrator.continue_task(t, cfg, note=x.get("note") or NOTE, window=False)
        return "started", (f"job {job.id}" if job is not None else "; ".join(lines))
    if j.meta.get("kind") != "claude" or not j.meta.get("session_id"):
        return "skipped", f"job {j.id} ({j.meta.get('kind')}) has no session to resume: start it again by hand"
    return _resume_bare(j, x.get("note") or BARE_PROMPT)


def _resume_bare(j, prompt=BARE_PROMPT):
    import argparse
    import contextlib
    import io
    from . import cli_jobs, jobs
    ns = argparse.Namespace(job=j.id, prompt=prompt, brief=None, title=None, permission_mode=None, model=None, model_why=None,
                            max_budget_usd=None, no_contract=False, no_window=True, wait=None, billing=None)
    with contextlib.redirect_stdout(io.StringIO()):
        cli_jobs.cmd_resume(ns)
    new = jobs.where("parent", j.id)
    return ("started", f"job {new[-1].id}") if new else ("failed", "no job started")


def lost_jobs():
    """[plan entries] of the jobs a machine restart lost (`recover_jobs.collect`), with their candidates."""
    from . import bootinfo, recover_jobs
    bt = bootinfo.boot_ts()
    if bt is None:
        return []
    cands, _done = recover_jobs.collect(bt)
    return [{"job": c["job"].id, "task": c["key"] if c["kind"] == "task" else None, "_c": c, "bt": bt}
            for c in cands if stopall_items.mine("jobs", {"task": c["key"] if c["kind"] == "task" else None})]


# --- panes --------------------------------------------------------------------------------------------------------
def _pane_ok(pane):
    from . import eureka_ids
    return (type(pane) is int and 1 <= pane <= 7) or (eureka_ids.kind(pane) in ("eureka", "overview")
                                                      and eureka_ids.valid(pane))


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


def _noted(x, own):
    try:
        return stop_pane(x, own, stop=False)
    except Exception:  # noqa: BLE001 - its stop looks again and says what is wrong
        return x


def stop_pane(x, own=None, stop=True):
    """Like the page's Stop (`termsess.stop`, whole tree) but the pane stays in the intended record and its session
    id stays: Stop all is no deliberate removal. Notes first whether it was mid-turn and whether its watch was armed.
    The caller's own pane (`own`: its dir) is only noted (`own`: True): `stop_all` stops it last, its state written."""
    from . import termrestart, termsess
    d = termsess.pane_path(x["key"], x["pane"])
    act = termrestart._json(d / "activity.json")
    mid = bool(act) and bool(termrestart._turn(act, d))
    try:
        armed = termrestart.note_watch(d, x["pane"])
    except StoreError:                          # what the pane owns cannot be asked: its stop goes on, its watch is armed again
        armed = True
    if own is not None and str(d) == own:
        return dict(x, mid=mid, armed=armed, own=True)
    if stop:
        termsess.stop(x["key"], x["pane"])
    return dict(x, mid=mid, armed=armed)


def stop_own(x):
    """The caller's own pane, last (this process ends with it)."""
    from . import termsess
    termsess.stop(x["key"], x["pane"])


def first_message(pane, when, armed, mid, asked=None, d=None):
    """The boot restore's first message (`termrestore.first_message`), for Stop all: fixed text, ISO time, own ids (`d`)."""
    from . import termrecord, termrestart
    extra = " It was in the middle of a turn when Stop all stopped it." if mid else ""
    if armed:
        return termrestart.rearm(pane, f"Restart all at {when}, after Stop all", asked, d) + extra
    if mid:
        return (f"[ccbridge] Stop all stopped this pane; Restart all at {when} started it again with the same "
                f"conversation.{extra} {termrecord.go_on(d, brief=True)}")
    return None


def start_pane(x, cfg, by, when):
    from . import termclose, termrecord, termrestart, termsess
    key, repo, pane = x["key"], x["repo"], x["pane"]
    if not os.path.isdir(repo):
        return "skipped", "its folder is gone"
    if termsess.kind(pane) == "overview":
        from .overview_pane import GONE
        return "skipped", GONE
    d = termsess.pane_path(key, pane)
    lives = termsess._lives(termsess._host(termsess.read_state(d)), d)
    if lives is not False:
        return "skipped", "already running" if lives else "ps could not tell whether its host runs"
    if termsess.kind(pane) == "claude" and termclose.closed(d):
        return "skipped", "it was closed"      # Ve's Close since Stop all
    if x.get("boot"):                          # a recorded pane the boot did not bring back: the boot restore's way
        from . import bootinfo, termrestore
        item = {"key": key, "repo": repo, "pane": pane, "watch": bool(x.get("watch"))}
        return termrestore.start_pane(cfg, item, bootinfo.boot_ts() or _now())
    left, asked = termrecord.watch_left(d)
    asked = termrestart._asked(d) or asked
    eureka = termsess.kind(pane) == "eureka"
    armed = bool(eureka or x.get("armed") or left)
    note = first_message(pane, when, armed, x.get("mid"), asked, d)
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
    else:                                      # a start that fails: the page's next Start arms the watch again
        what = {"armed": armed, "asked": asked} if termsess.kind(pane) == "claude" else None
        got = termrecord.start_owing(d, what, lambda: termsess.start(
            key, repo, pane, prelude=termsess.replay(key, pane) + sep, restart=spec, asked=asked))
    termrestart.log({"at": _now(), "repo": repo, "pane": pane, "reason": "Restart all", "mode": termrecord.mode(d, "resume"),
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
    from . import stopall_merge
    return stopall_merge.live(stopall_merge.stored)


def stop_merge(x):
    from . import stopall_merge
    return stopall_merge.stop(x, _stop_merge)


def _stop_merge(x):
    """Kill the running batch's suite tree; its runner sees the lock (`stopall.halting`), puts the batch back at the
    queue's front and exits. No runner: put back here. Main is never touched."""
    from . import mergeq, mergeq_run, suite_scope
    from . import mergeq_patch as mp
    name, st = x["name"], mergeq.read(x["name"])
    r = st.get("running")
    if not r or r.get("id") != x["batch"] or r.get("ff") or r.get("about"):
        return None
    if mergeq.runner_alive(st):
        if brake_people.several() and mergeq.runner_free(name):     # the core's own, in another home: it looks at this person's brake itself
            return x
        end = _now() + RUNNER_WAIT_S
        while _now() < end and brake_people.still(name, x["batch"]):
            mp.kill_suite(mergeq.qdir(name) / "wt")     # each look: a suite started just before the lock too
            _sleep(0.5)
        if brake_people.still(name, x["batch"]):
            raise RuntimeError("its runner is still in a step (prepare / merge); it puts the batch back at the queue's front and exits at its next check")
        return x
    suite_scope.end_left(mergeq.qdir(name) / "wt")
    mergeq_run.requeue_front(name, mergeq.in_batch(st))
    mergeq.update(name, lambda s: s.update(running=None) if (s.get("running") or {}).get("id") == x["batch"] else None)
    return x


def merge_plan(d):
    from . import mergeq
    repos = {m.get("name"): m.get("repo") for m in d["stopped"]["merge"]}
    names = list(repos) + [n for n, st in mergeq.states(everyones=True) if mergeq.needs_runner(st) and brake_people.any_mine(st)]
    sts = {n: mergeq.read(n) for n in dict.fromkeys(x for x in names if x)}
    return [{"name": n, "repo": repos.get(n) or st.get("repo"), "batch": None, "queued": len(st.get("queue") or [])}
            for n, st in sts.items()]


def start_merge(x, cfg, by, when):
    from . import mergeq, mergeq_outside
    outside = mergeq_outside.ensure(x["name"])
    if not outside and not mergeq.needs_runner(mergeq.read(x["name"])):
        return "skipped", "its queue is empty"
    lines = mergeq.ensure_runner(x["name"]) + outside
    return ("started", "; ".join(lines)) if lines else ("skipped", "a runner runs already")


# --- the contract `stopall` uses ----------------------------------------------------------------------------------
def find(cfg, only=None):
    """-> ({kind: [items running now]}, errors)."""
    from . import reqbg_stopall
    found, errors = {"jobs": [], "panes": [], "merge": [], "bg": []}, []
    looks = {"jobs": live_jobs, "panes": live_panes, "merge": live_merge,
             "bg": lambda: reqbg_stopall.find(cfg)}
    for kind, fn in looks.items():
        if only and kind != only:
            continue
        try:
            found[kind] = [x for x in fn() if kind != "bg" or stopall_items.mine(kind, x)]     # a job by its row: `live_jobs`
            errors += {x.pop("brake") for x in found[kind] if isinstance(x, dict) and "brake" in x}      # found without the store: said once
        except Exception as e:  # noqa: BLE001 - one kind failing to look never keeps the others running
            errors.append(f"{kind}: could not look: {type(e).__name__}: {e}"[:300])
    return found, errors


def stop_everything(cfg, only=None, found=None, soft=False, before=None):
    """Stop what `find` lists (or `found`), every item in a thread of its own; `soft`: background work gets SIGTERM
    only (`stopall_bg.stop`). `before` ({kind: [items]}): told what will be stopped, before the first one is. -> ({kind: [items stopped]}, errors)."""
    from . import reqbg_stopall, stopall_bg
    found, errors = find(cfg, only) if found is None else (dict(found), [])
    got = {k: [] for k in found}
    try:
        own = own_pane_dir() if found.get("panes") else None
    except Exception:  # noqa: BLE001 - not known: every pane stops at once, as before
        own = None
    stops = {"jobs": stop_job, "panes": lambda x: stop_pane(x, own), "merge": stop_merge,
             "bg": lambda x: reqbg_stopall.stop(x, soft)}

    def one(kind, x):
        try:
            r = stops[kind](x)
            if r is not None:
                got[kind].append(r)
        except stopall_bg.Unsure as e:        # stopped, but whether it is gone could not be looked at
            got[kind].append(e.item)
            errors.append(f"{label(kind, x)}: {e}"[:300])
        except Exception as e:  # noqa: BLE001 - recorded, never aborts the others
            errors.append(f"{label(kind, x)}: {type(e).__name__}: {e}"[:300])
    if before:
        before(dict(found, panes=[_noted(x, own) for x in found.get("panes") or []]))
    ths = [threading.Thread(target=one, args=(k, x), daemon=True) for k in found for x in found[k]]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    return got, errors


def plan(d, cfg):
    """-> ([(kind, entry)] in Restart all's order, errors): the panes, jobs Stop all stopped, the merge runners
    with work, the background work, then recorded panes not running and the jobs a restart lost."""
    out, errors = [], []
    out += [("panes", dict(p)) for p in d["stopped"]["panes"]]
    out += [("jobs", dict(j)) for j in d["stopped"]["jobs"]]
    for kind, fn in (("merge", lambda: merge_plan(d)), ("bg", lambda: [dict(x) for x in d["stopped"].get("bg") or [] if isinstance(x, dict)]), ("panes", lambda: [w for w in waiting(d) if w["boot"]]),
                     ("jobs", lost_jobs)):
        try:
            out += [(kind, x) for x in fn()]
        except Exception as e:  # noqa: BLE001 - what could be read still restarts
            errors.append(f"{kind}: could not look: {type(e).__name__}: {e}"[:300])
    return out, errors


def start(kind, x, cfg, by, when):
    """-> ("started" | "skipped" | "failed", why)."""
    from . import reqbg_stopall
    return {"jobs": start_job, "panes": start_pane, "merge": start_merge,
            "bg": reqbg_stopall.start}[kind](x, cfg, by, when)


def busy(cfg, found):
    """What a safe Stop all waits for (`stopall_safe.busy`)."""
    from . import stopall_safe
    return stopall_safe.busy(cfg, found)
