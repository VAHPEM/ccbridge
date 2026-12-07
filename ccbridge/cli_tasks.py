# -*- coding: utf-8 -*-
"""CLI: `task new/list/show/continue/finish/abandon/hold/ask-ve/note`."""
import argparse
import os

from . import ab_experiment, config, digest, jobs, jobtokens, orch_mast, orchestrator, resources, tasks
from .cli_base import UsageError, check_mode, read_text_arg, title_of
from .cli_board import cmd_tick
from .runner import chrome_fields


# --- tasks --------------------------------------------------------------------------------------
def _holds_arg(values):
    try:
        return resources.parse(values)
    except resources.ResourceError as e:
        raise UsageError(str(e))


def cmd_task_new(args):
    holds = _holds_arg(args.hold)       # a bad name is refused before anything is read or created
    race = getattr(args, "race", None)
    allow_mac = bool(getattr(args, "allow_mac", False))
    try:
        config.check_model(args.model or "")     # before a race record or a task is written
    except ValueError as e:
        raise UsageError(f"--model: {e}")
    if race is not None and allow_mac:
        raise UsageError("--race with --allow-mac is refused: --allow-mac holds the exclusive mac-desktop (one mouse "
                         "and keyboard), so the workers would run one after the other, which is no race")
    rq = {k: getattr(args, k, None) for k in ("req", "after", "base")}
    if race is not None and any(rq.values()):
        raise UsageError("--race with --req / --after / --base is refused")
    if race is not None:
        try:
            orchestrator.race_check_args(race, args.worktree, holds)
        except orchestrator.OrchestratorError as e:
            raise UsageError(str(e))
    plan = None
    if getattr(args, "plan", None):
        try:
            plan = orchestrator.plan_of(args.plan).id
        except (orchestrator.OrchestratorError, LookupError) as e:
            raise UsageError(str(e))
    cfg = config.load()
    try:        # Mast on by itself for untrusted work; a refused opt-out / fail-closed start: before anything exists
        mast_policy, mast_rec, mast_lines = orch_mast.auto_decide(
            cfg, args.mast, args.no_mast, args.why, args.untrusted, args.allow_labhand, holds, args.chrome,
            getattr(args, "repo_test", None), getattr(args, "repo_test_commit", None) or ())
    except orch_mast.MastRefused as e:
        raise UsageError(str(e))
    spec = read_text_arg(args.spec, "spec")
    checklist = read_text_arg(args.checklist, "checklist")
    title = args.title or title_of(spec, "task")
    # REQ-16 C3: a verify that already passes on the base refuses the task before anything exists; a race lints once
    mast_lines = mast_lines + orchestrator.verify_lint(
        cfg, args.repo, checklist, getattr(args, "allow_passing", None), args.worktree, args.link or [],
        rq.get("base"), args.set or [])
    if race is not None:
        rec, lines = orchestrator.create_race(
            cfg, args.repo, title, spec, checklist, race, worktree_mode=args.worktree, links=args.link or [],
            model=args.model or "", mode=check_mode(args.permission_mode) if args.permission_mode else None,
            sets=args.set or [], allow_labhand=args.allow_labhand, window=not args.no_window,
            mast_policy=mast_policy, mast_auto=mast_rec, plan=plan, chrome=args.chrome)
        print("\n".join(mast_lines + lines))
        for sid in (rec or {}).get("siblings") or []:
            print(f"  run board: {orchestrator.board_url(cfg, sid)}")
        if args.wait:
            return cmd_tick(argparse.Namespace(wait=args.wait, interval=10, no_window=args.no_window))
        return 0
    t, lines = orchestrator.create_task(
        cfg, args.repo, title, spec, checklist, worktree_mode=args.worktree, links=args.link or [],
        model=args.model or "", mode=check_mode(args.permission_mode) if args.permission_mode else None,
        sets=args.set or [], allow_labhand=args.allow_labhand, allow_mac=allow_mac, window=not args.no_window,
        holds=holds, mast_policy=mast_policy, mast_auto=mast_rec, plan=plan, chrome=args.chrome,
        no_ab=bool(getattr(args, "no_ab", False)), **rq)
    print("\n".join(mast_lines + lines))
    print(f"  dossier {t.dir}")
    print(f"  run board: {orchestrator.board_url(cfg, t.id)}" + (f" (plan {plan})" if plan else ""))
    if args.wait:
        return cmd_tick(argparse.Namespace(wait=args.wait, interval=10, no_window=args.no_window))
    return 0


def cmd_task_list(args):
    ts = tasks.all_tasks()
    if not args.all:
        ts = [t for t in ts if t.status() not in tasks.FINAL] + [t for t in ts if t.status() in tasks.FINAL][-3:]
    if not ts:
        print("no tasks")
    for t in ts:
        d = t.data
        print(f"{t.id:<36} {_status(t):<18} {os.path.basename(d.get('repo') or '')}"
              f"{' (wt)' if d.get('worktree') else ''} · {len(d.get('jobs') or [])} job(s) · {d.get('title')}")
    return 0


def _status(t):
    """`chờ REQ-<n>` for a task waiting for a REQ (`--after`), else the status; `--req` tasks name their REQ."""
    st, d = t.status(), t.data
    if st == "waiting_req":
        return f"chờ {d.get('after_req')}"
    return f"{st} ({d['req']})" if d.get("req") else st


def _tail(text, n):
    lines = text.rstrip("\n").splitlines()
    return "\n".join(lines[-n:])


def cmd_task_show(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    d = t.data
    print(f"TASK {t.id} · {_status(t)} · {d.get('title')}")
    if d.get("req") or d.get("after_req") or d.get("base_req_commit"):
        print(" · ".join(x for x in (d.get("req") and f"Eureka task of {d['req']} (finishes --no-commit)",
                                      d.get("after_req") and f"after {d['after_req']}",
                                      d.get("base_req_commit") and f"base {d['base_req_commit'][:10]}") if x))
    print(f"repo {d.get('repo')} · workdir {d.get('workdir')}"
          + (f" · branch {d.get('branch')} from {d.get('base_branch')} ({d.get('worktree_reason')})"
             if d.get("worktree") else ""))
    print(f"run {d.get('beacon_run')} · mode {d.get('permission_mode')} · model {d.get('model') or 'default'}"
          f" · wired {bool(d.get('wired'))}"
          + (" (was wired before)" if d.get("pre_wired") else ""))
    print(f"run board: {orchestrator.board_url(cfg, t.id)}")
    if d.get("plan"):
        print(f"plan {d['plan']}")
    for ln in ab_experiment.lines(d):            # one line per experiment the task is in
        print(ln)
    links = d.get("links") if isinstance(d.get("links"), dict) else {}
    if d.get("mode") == "plan":
        print("links " + (", ".join(f"{k} -> {v}" for k, v in sorted(
            links.items(), key=lambda kv: (len(kv[0]), kv[0]))) if links else "none") + " (`ccbridge plan link`)")
    ve = d.get("needs_ve") if isinstance(d.get("needs_ve"), dict) else None
    if ve:
        print(f"NEEDS VE: {ve.get('question')} (since {ve.get('since')}; `ccbridge task ask-ve {t.id} --clear`)")
    holds = list(d.get("holds") or [])
    print("holds " + (", ".join(holds) if holds else "nothing") + " (exclusive resources, for each new job)")
    access = (["labhand (the lab VMs)"] if d.get("allow_labhand") else []) + \
        (["mac: labhand-mac (this Mac's mouse, keyboard, screen)"] if d.get("allow_mac") else [])
    if d.get("mast"):
        access[0:1] = [f"labhand through Mast (policy {d['mast'].get('policy')}"
                       + (f"; audit and taint {d['mast_dir']}/audit" if d.get("mast_dir") else "") + ")"]
    if access:
        print("access " + "; ".join(access))
    if orch_mast.auto_show(d.get("mast_auto"), d):
        print(orch_mast.auto_show(d.get("mast_auto"), d))
    if d.get("mode") != "plan":
        off = chrome_fields(cfg, d)["chrome_off"]      # what the next job gets
        print("browser " + (f"off: {off}" if off else "on (--chrome)"))
    if t.status() == "queued":
        why = resources.reason(resources.blockers(t.id, holds)) if holds else ""
        print("queued: " + (why or "waiting for a free slot (`ccbridge tick` starts it)"))
    if t.status() == tasks.HELD:
        print(f"held: not started; read its spec, then `ccbridge task continue {t.id}`")
    tok = jobtokens.line(jobtokens.of_view(t))         # a plan: its linked tasks' jobs
    if tok:
        print(tok + (" (linked tasks)" if d.get("mode") == "plan" else ""))
    for j in t.jobs:
        r, st = j.result or {}, j.status()
        held = jobs.holds_now(j)
        short = jobtokens.short(jobtokens.of_job(j, st))
        print(f"  job {j.id} · {st} · {digest.fmt_dur(j.elapsed())}" + (f" · {r['why']}" if r.get("why") else "")
              + (f" · {short}" if short else "") + (f" · holds {', '.join(held)}" if held else ""))
    print("\nSPEC (head):\n" + "\n".join(t.read("spec.md").splitlines()[:args.spec_lines]))
    print("\nDECISIONS (tail):\n" + _tail(t.read("decisions.md"), args.tail))
    print("\nPROGRESS (tail):\n" + _tail(t.read("progress.md"), args.tail))
    if t.status() not in tasks.FINAL:
        try:
            print("\n" + orchestrator.questions_text(cfg, t))
        except Exception as e:  # noqa: BLE001 - the run may not exist yet
            print(f"\n(ledger not readable: {e})")
        a = orchestrator.attention(orchestrator.task_view(cfg, t))
        print("\nNEEDS YOU: " + (a or "nothing"))
    return 0


def cmd_task_continue(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    job, lines = orchestrator.continue_task(t, cfg, note=args.note, window=not args.no_window,
                                            accept_policy=getattr(args, "accept_policy", False))
    print("\n".join(lines))
    return 0


def cmd_task_finish(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    msg = read_text_arg(args.message_file, "message") if args.message_file else args.message
    if getattr(args, "no_queue", False) != bool((getattr(args, "why", None) or "").strip()):
        raise UsageError("--no-queue needs --why \"<reason>\" (and --why goes only with --no-queue)")
    for line in orchestrator.finish_task(t, cfg, commit=not args.no_commit, message=msg, trailers=args.trailer,
                                         force=args.force, no_queue_why=getattr(args, "why", None)):
        print(line)
    print(f"task {t.id} done")
    return 0


def cmd_task_abandon(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.abandon_task(t, cfg, args.why)))
    return 0


def cmd_task_hold(args):
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.set_holds(t, args.resources, clear=args.clear, why=args.why or "",
                                                no_mast=args.no_mast)))
    return 0


def cmd_task_ask_ve(args):
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.ask_ve(t, args.question, clear=args.clear)))
    return 0


def cmd_task_note(args):
    orchestrator.refuse_inside_worker()
    t = tasks.resolve(args.task)
    t.note(args.text)
    print(f"noted in {t.p('progress.md')}")
    return 0


def cmd_race(args):
    """`ccbridge race TASK|RACE_ID`: read-only (the winner is decided by `tick` / `board`)."""
    cfg = config.load()
    rec = orchestrator.orch_race.resolve(args.race)
    w = rec.get("winner")
    print(f"RACE {rec['id']} · {rec.get('n')} workers · {rec.get('title')} · "
          + (f"winner {w} (since {rec.get('won')})" if w else "no winner yet"))
    for t in orchestrator.orch_race.siblings(rec):
        d, st = t.data, t.status()
        j = t.last_job
        lost = f" · lost to {d.get('race_lost_to')}" if st == "lost" else ""
        print(f"  {t.id:<40} {st:<18}{lost}" + (f" · job {j.id} {j.status()}" if j else " · no job")
              + f" · worktree {d.get('workdir')}" + (" <- winner" if t.id == w else ""))
        if st in tasks.FINAL:
            why = d.get("abandoned_why")
            print(f"      {st}" + (f": {why}" if why else ""))
            continue
        try:
            s = orchestrator.orch_race.state_of(cfg, t)
        except Exception as e:  # noqa: BLE001 - one unreadable ledger must not hide the others
            print(f"      (ledger not readable: {e})")
            continue
        print("      " + (", ".join(f"{p['id']} {p['status']}" for p in s["problems"]) if s else "(no ledger yet)"))
    for h in rec.get("history") or []:
        print(f"  {h['ts']} · {h['event']} {h['task']}" + (f" · {h['why']}" if h.get("why") else ""))
    return 0
