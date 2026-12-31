# -*- coding: utf-8 -*-
"""CLI: `task new/list/show/continue/finish/abandon/hold/ask-ve/note`."""
import argparse
import os

from . import ab_experiment, billing, brief, cli_names, cli_next, config, desk, digest, jobhand, jobs, jobsays, jobtokens, localmodel, next_merge, next_step, orch_take, orch_vlint, orchestrator, plan_links, plan_ties, resources, review_steps, small_path, store_public, task_kinds, tasks, untrusted, workercheck
from .cli_base import UsageError, check_mode, read_text_arg, title_of
from .cli_board import cmd_tick
from .runner import chrome_fields
from . import model_route, model_table


# --- tasks --------------------------------------------------------------------------------------
def _holds_arg(values):
    try:
        return resources.asked(values)[0]     # as the task will hold them: for the checks before it exists
    except resources.ResourceError as e:
        raise UsageError(str(e))


def cmd_task_new(args):
    try:
        small_path.check_args(args)
    except ValueError as e:
        raise UsageError(str(e))
    holds = _holds_arg(args.hold)       # a bad name is refused before anything is read or created
    allow_mac = bool(getattr(args, "allow_mac", False))
    try:
        config.check_model(args.model or "")     # before a task is written
    except ValueError as e:
        raise UsageError(f"--model: {e}")
    rq = {k: getattr(args, k, None) for k in ("req", "after", "base")}
    plan = None
    if getattr(args, "plan", None):
        try:
            plan = orchestrator.plan_of(args.plan).id
        except (orchestrator.OrchestratorError, LookupError) as e:
            raise UsageError(str(e))
    cfg = config.load()
    try:
        step = plan_ties.asked(cfg, plan, getattr(args, "step", None), getattr(args, "step_why", None))
        kind = task_kinds.asked(args, plan, step.get("step_wanted"))
    except orchestrator.OrchestratorError as e:
        raise UsageError(str(e))
    if why := desk.new_refusal(args, holds, cfg):
        raise UsageError(why)
    bill = getattr(args, "billing", None)
    try:
        localmodel.checked(cfg, args.model, bill)
    except localmodel.Refused as e:
        raise UsageError(f"--model: {e}")
    extra = dict({"billing": bill} if bill else {}, **cli_next.fields(args), **step, **({"allow_desktop": True} if desk.given(vars(args)) else {}))
    model_why = model_table.new_task(cfg, args, holds, extra)      # also decides whether an A/B experiment names the model: before its draw
    _billing_check(bill, args, holds, False)        # API billing never for untrusted work: before anything exists
    try:        # Mast on by itself for untrusted work; a refused opt-out / fail-closed start: before anything exists
        mast_policy, mast_rec, mast_lines = untrusted.auto_decide(
            cfg, args.mast, args.no_mast, args.why, args.untrusted, args.allow_labhand, holds, args.chrome,
            getattr(args, "repo_test", None), getattr(args, "repo_test_commit", None) or ())
    except untrusted.MastRefused as e:     # ext.MastUnavailable too: the plugin absent or broken
        raise UsageError(str(e))
    _billing_check(bill, args, holds, mast_policy is not None)     # ... nor for work Mast was chosen for
    billing.tell(bill)
    if args.small:
        if mast_policy is not None:      # a lab hold
            raise UsageError("--small does not go with work that needs Mast (a lab hold): use --spec and --checklist")
        spec, checklist, more = small_path.prepare(cfg, args)
        extra.update(more)
        mast_lines = mast_lines + [f"small: model {args.model} ({model_why or more['small']['model_why']})"]
    else:
        spec, checklist = read_text_arg(args.spec, "spec"), read_text_arg(args.checklist, "checklist")
        checklist, left = workercheck.split(checklist)      # `check: worker`: the worker proposes the command
        extra.update({"worker_checks": left} if left else {})
    # read by the merge by rule: a task without the list always waits for its orchestrator
    extra["allow_passing"] = sorted(orch_vlint.allowed(getattr(args, "allow_passing", None), orch_vlint.parse(checklist)))
    title = args.title or title_of(spec, "task")
    # REQ-16 C3: a verify that already passes on the base refuses the task before anything exists
    mast_lines = mast_lines + orchestrator.verify_lint(
        cfg, args.repo, checklist, getattr(args, "allow_passing", None), args.worktree, args.link or [],
        rq.get("base"), args.set or [])
    mast_lines = mast_lines + task_kinds.hint(kind["kind"], title, checklist)
    t, lines = orchestrator.create_task(
        cfg, args.repo, title, spec, checklist, worktree_mode=args.worktree, links=args.link or [],
        model=args.model or "", model_why=model_why, mode=check_mode(args.permission_mode) if args.permission_mode else None,
        sets=args.set or [], allow_labhand=args.allow_labhand, allow_mac=allow_mac, window=not args.no_window,
        holds=args.hold, mast_policy=mast_policy, mast_auto=mast_rec, plan=plan, chrome=args.chrome,
        no_ab=bool(getattr(args, "no_ab", False)), open_model=model_route.open_model(args), extra=extra or None, **kind, **rq)
    print("\n".join(mast_lines + lines + (plan_ties.tie_new(cfg, t) if step.get("step_wanted") else [])))
    print(f"  dossier {t.dir}")
    print(cli_names.line(t))
    print(f"  run board: {orchestrator.board_open(cfg, t.id)}" + (f" (plan {plan})" if plan else ""))
    print(f"  model {model_table.shown(t.data)}")
    if args.wait:
        return cmd_tick(argparse.Namespace(wait=args.wait, interval=10, no_window=args.no_window))
    return 0


def _billing_check(bill, args, holds, mast):
    try:
        billing.check(bill, mast=mast or args.mast is not None or bool(args.untrusted), labhand=args.allow_labhand,
                      holds=holds, chrome=args.chrome, cfg=config.load())
    except billing.Refused as e:
        raise UsageError(str(e))


def cmd_task_list(args):
    if store_public.in_box() and (doc := store_public.listed()):
        print(store_public.age(doc))
        rows = doc["tasks"]
    else:
        rows = [{"final": t.status() in tasks.FINAL, "line": t} for t in tasks.all_tasks()]
    if not args.all:
        rows = [r for r in rows if not r["final"]] + [r for r in rows if r["final"]][-3:]
    if not rows:
        print("no tasks" + store_public.nothing())
    for r in rows:
        print(r["line"] if isinstance(r["line"], str) else list_line(r["line"]))
    return 0


def list_line(t):
    d = t.data
    return (f"{t.id:<36} {_status(t):<18} {os.path.basename(d.get('repo') or '')}"
            f"{' (wt)' if d.get('worktree') else ''} · {len(d.get('jobs') or [])} job(s) · {d.get('title')}")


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
    if store_public.in_box() and (doc := store_public.shown(args.task)):
        print(store_public.age(doc))
    else:
        t = tasks.resolve(args.task)
        doc = dict(show_parts(config.load(), t), **{k: t.read(k + ".md") for k in store_public.TEXTS})
    spec, tail = getattr(args, "spec_lines", None), getattr(args, "tail", None)
    if brief.on(args):
        print(brief.task_show(doc, args.task or "last", spec, tail))
        return 0
    spec, tail = 40 if spec is None else spec, 25 if tail is None else tail
    print(doc["head"])
    print("\nSPEC (head):\n" + "\n".join(doc["spec"].splitlines()[:spec]))
    print("\nDECISIONS (tail):\n" + _tail(doc["decisions"], tail))
    print("\nPROGRESS (tail):\n" + _tail(doc["progress"], tail))
    if doc["end"]:
        print(doc["end"])
    return 0


def show_parts(cfg, t):
    """What `task show` prints of a task before and after its texts. -> {"head", "end"}; `store_public.write` keeps them for the box."""
    d, head, end = t.data, [], []
    say, last = head.append, end.append
    say(f"TASK {t.id} · {_status(t)} · {d.get('title')}")
    if d.get("req") or d.get("after_req") or d.get("base_req_commit"):
        say(" · ".join(x for x in (d.get("req") and f"Eureka task of {d['req']} (finishes --no-commit)",
                                      d.get("after_req") and f"after {d['after_req']}",
                                      d.get("base_req_commit") and f"base {d['base_req_commit'][:10]}") if x))
    say(f"repo {d.get('repo')} · workdir {d.get('workdir')}"
          + (f" · branch {d.get('branch')} from {d.get('base_branch')} ({d.get('worktree_reason')})"
             if d.get("worktree") else ""))
    say(f"run {d.get('beacon_run')} · mode {d.get('permission_mode')} · model {model_table.shown(d)}"
          f" · wired {bool(d.get('wired'))}"
          + (" (was wired before)" if d.get("pre_wired") else ""))
    say(f"run board: {orchestrator.board_open(cfg, t.id)}")
    if d.get("plan"):
        say(f"plan {d['plan']}" + plan_ties.shown(t))
    if task_kinds.shown(d):
        say(task_kinds.shown(d))
    if small_path.show(d):
        say(small_path.show(d))
    for ln in ab_experiment.lines(d):            # one line per experiment the task is in
        say(ln)
    if d.get("mode") == "plan":
        say("links " + (plan_links.text(d.get("links")) or "none") + " (`ccbridge plan link`)")
    if low := next_step.low_left(d):
        say(low)
    for ln in review_steps.show(cfg, t) + next_merge.show(cfg, t):
        say(ln)
    ve = d.get("needs_ve") if isinstance(d.get("needs_ve"), dict) else None
    if ve:
        asks = ve.get("asks") if isinstance(ve.get("asks"), list) else [ve]
        for a in asks:
            say(f"NEEDS VE: {a.get('question')} (since {a.get('since')}; " + (f"{a['id']}; " if a.get("id") else "") + f"`ccbridge task ask-ve {t.id} --clear`)")
        for q in sorted(set(ve.get("ids") or ()) - {a.get("id") for a in asks}):
            say(f"VE ANSWERED {q}: `ccbridge ask take {q}`; until then this task's automatic steps wait")
    holds = list(d.get("holds") or [])
    many = d.get("hold_amounts") or {}
    say("holds " + (", ".join(f"{h}={many[h]}" if h in many else h for h in holds) if holds else "nothing") + " (exclusive resources, for each new job)")
    access = (["labhand (the lab VMs)"] if d.get("allow_labhand") else []) + \
        (["mac: labhand-mac (this Mac's mouse, keyboard, screen)"] if d.get("allow_mac") else []) + \
        ([f"desktop: {desk.told(d)}"] if desk.given(d) else [])
    if d.get("mast"):
        access[0:1] = [f"labhand through Mast (policy {d['mast'].get('policy')}"
                       + (f"; audit and taint {d['mast_dir']}/audit" if d.get("mast_dir") else "") + ")"]
    if access:
        say("access " + "; ".join(access))
    if d.get("had_labhand"):
        say("lab access given back: no lab for its next jobs, never the API")
    if untrusted.auto_show(d.get("mast_auto"), d):
        say(untrusted.auto_show(d.get("mast_auto"), d))
    if d.get("mode") != "plan":
        off = chrome_fields(cfg, d)["chrome_off"]      # what the next job gets
        say("browser " + (f"off: {off}" if off else "on (--chrome)"))
        say("billing " + billing.label(billing.with_chrome(cfg, d)) + " (next job; `task continue --billing`)")
    if t.status() == "queued":
        why = resources.reason(resources.blockers(t.id, resources.claims(d), given=many))
        say("queued: " + (why or t.data.get("round_why") or "waiting for a free slot (`ccbridge tick` starts it)"))
    if t.status() == tasks.HELD:
        say(f"held: not started; read its spec, then `ccbridge task continue {t.id}`")
    tok = jobtokens.line(jobtokens.of_view(t))         # a plan: its linked tasks' jobs
    if tok:
        say(tok + (" (linked tasks)" if d.get("mode") == "plan" else ""))
    for j in t.jobs:
        r, st = j.result or {}, j.status()
        held = jobs.holds_now(j)
        short = jobtokens.short(jobtokens.of_job(j, st))
        say(f"  job {j.id} · {st} · {digest.fmt_dur(j.elapsed())}" + (f" · {r['why']}" if r.get("why") else "")
              + (f" · {short}" if short else "") + (f" · holds {', '.join(held)}" if held else "")
              + (f" · billing {billing.label(j.meta)}" if j.meta.get("billing") else ""))
        for ln in jobsays.quoted(jobsays.left(j)):
            say("    " + ln)
    for ln in jobhand.lines(t, jobhand.last_ended(t.jobs)):
        last(ln)
    if t.status() not in tasks.FINAL:
        try:
            last("\n" + untrusted.withheld(t, "\n".join([orchestrator.questions_text(cfg, t), *workercheck.waiting(cfg, t)])))      # plugin absent: withheld
        except Exception as e:  # noqa: BLE001 - the run may not exist yet
            last(f"\n(ledger not readable: {e})")
        a = orchestrator.attention(orchestrator.task_view(cfg, t))
        last("\nNEEDS YOU: " + (a or "nothing"))
    return {"head": "\n".join(head), "end": "\n".join(end)}


def cmd_task_continue(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    model, choice, pre = getattr(args, "model", None), getattr(args, "billing", None), []
    if model or choice:
        orchestrator.refuse_inside_worker()
    _, why = model_table.continuing(args, t.data)
    rule = None
    if not t.data.get("review_of"):         # a review's model: `model_table.on_review`
        if (model and model != t.data.get("model")) or getattr(args, "opus_for", None):
            why = model_route.checked(cfg, args, t.data.get("repo") or t.data["workdir"], why, t)
        elif not model and (rule := model_route.escalated(t) or None):
            model = "opus"
    try:
        write = localmodel.change(t, cfg, model, choice, rule=rule, why=why)     # checked here, written once nothing refuses the continue
    except billing.Refused as e:
        raise UsageError(str(e))
    except ValueError as e:
        raise UsageError(f"--model: {e}" if model else str(e))
    job, lines = orchestrator.continue_task(t, cfg, note=args.note, window=not args.no_window,
                                            accept_policy=getattr(args, "accept_policy", False),
                                            apply=lambda: pre.extend(write()))
    print("\n".join(pre + lines + [f"model {model_table.shown(t.data)}"]))
    return 0


def cmd_task_finish(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    msg = read_text_arg(args.message_file, "message") if args.message_file else args.message
    if getattr(args, "no_queue", False) != bool((getattr(args, "why", None) or "").strip()):
        raise UsageError("--no-queue needs --why \"<reason>\" (and --why goes only with --no-queue)")
    if getattr(args, "into", None) is not None and not args.no_commit:
        raise UsageError("--in goes only with --no-commit")
    for line in orchestrator.finish_task(t, cfg, commit=not args.no_commit, message=msg, trailers=args.trailer,
                                         force=args.force, no_queue_why=getattr(args, "why", None),
                                         into=getattr(args, "into", None)):
        print(line)
    print("\n".join([f"task {t.id} done"] + orch_take.ended(t, cfg)))
    return 0


def cmd_task_abandon(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.abandon_task(t, cfg, args.why) + orch_take.ended(t, cfg)))
    return 0


def cmd_task_hold(args):
    t = tasks.resolve(args.task)
    change = orchestrator.give_back_lab if args.no_lab else orchestrator.set_holds
    print("\n".join(change(t, args.resources, clear=args.clear, why=args.why or "", no_mast=args.no_mast)))
    return 0


def cmd_task_ask_ve(args):
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.ask_ve(t, args.question, clear=args.clear)))
    return 0


def cmd_task_note(args):
    orchestrator.refuse_inside_worker()
    t = tasks.resolve(args.task)
    t.note(args.text)
    print(f"noted in {t.where('progress.md')}")
    return 0
