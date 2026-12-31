# -*- coding: utf-8 -*-
"""`req new|take|ask|sleep|reply|rule|result|fail|reject|cancel|ack|observe|list|show` and `eureka open|close|analyze`
(docs/design/EUREKA.md). Who may run which is `eureka_role.gate`'s (run by `cli.main` before these handlers)."""
import json

from . import billing, brief, config, eureka_release, eureka_sleep, eureka_store, orch_ident, orch_reqs, orchestrator, repoid_now, req_plan, req_titles
from .cli_base import UsageError, read_text_arg


def _print_req(d):
    print(f"{d['id']} {d['state']}")


def _farewell():
    """After a REQ's end: what the Eureka pane that it released still has to do (nothing for any other caller)."""
    for line in eureka_release.farewell():
        print(line)


def cmd_req_new(args):
    orchestrator.refuse_inside_worker()
    title = req_titles.check_title(getattr(args, "title", None))     # a person always gives one (exit 2 otherwise)
    _req, _created, lines = orchestrator.req_new(
        config.load(), args.repo, args.kind or ("experiment" if args.fast else None), args.question, args.decision, goal=args.goal, from_task=args.from_task,
        base=args.base, budget_sessions=args.budget_sessions, budget_usd=args.budget_usd, default=args.default,
        blocks=args.blocks or (), follow_up=args.follow_up, approved_by=args.approved_by, words=args.words,
        claimed=getattr(args, "as_name", None), title=title, plan=getattr(args, "plan", None), fast=args.fast)   # `--owner` / `--as`: refused under a pane
    print("\n".join(x for x in lines if x))


def cmd_req_take(args):
    orchestrator.refuse_inside_worker()
    _print_req(orchestrator.req_take(args.req))


def cmd_req_ask(args):
    orchestrator.refuse_inside_worker()
    handoff = _handoff(args.handoff_file) if args.handoff_file else None
    _print_req(orchestrator.req_ask(args.req, args.question, handoff=handoff))


def _handoff(path):
    try:
        return read_text_arg(path, "handoff")
    except UnicodeDecodeError:
        raise UsageError(f"the handoff {path} is not UTF-8 text")


def cmd_req_sleep(args):
    orchestrator.refuse_inside_worker()
    d, there = orchestrator.req_sleep(config.load(), args.req, _handoff(args.handoff_file), until=args.until)
    print(f"{d['id']} {eureka_sleep.text(d)}; handoff {d['sleep']['handoff']}")
    for line in there:
        print(f"there already, so it wakes nothing (act on it now if it needs you): {line}")
    print("End your own background commands, then your turn: this pane closes, a fresh Eureka goes on from the handoff.")
    for line in eureka_release.farewell()[1:]:       # its closing line is the one above
        print(line)


def cmd_req_reply(args):
    orchestrator.refuse_inside_worker()
    d = orchestrator.req_reply(args.req, args.answer)
    _print_req(d)
    if eureka_sleep.waits(d):        # it slept: the answer woke it, its fresh Eureka opens now
        print(orch_reqs._open_pane(config.load(), repoid_now.of(d), owner=d.get("owner")))


def cmd_req_rule(args):
    orchestrator.refuse_inside_worker()
    rid = orchestrator.resolve_req(args.req)
    sha = orchestrator.req_rule(rid, read_text_arg(args.file, "rule"))
    print(f"rule of {rid} locked (sha256 {sha})")


def cmd_req_result(args):
    orchestrator.refuse_inside_worker()
    if args.override and not args.why:
        raise UsageError("--override needs --why (why the verdict differs from the analysis)")
    if args.why and not args.override:
        raise UsageError("--why goes with --override")
    md = read_text_arg(args.file, "result")
    rj = read_text_arg(args.json, "result JSON") if args.json else None
    ev = read_text_arg(args.evidence, "judgment evidence") if args.evidence else None
    d = orchestrator.req_result(args.req, args.verdict, md, result_json=rj,
                                override_why=args.why if args.override else None, evidence=ev)
    print(f"{d['id']} {d['state']} verdict {d['verdict']}" + (" (override)" if d.get("override") else ""))
    _farewell()


def cmd_req_fail(args):
    orchestrator.refuse_inside_worker()
    _print_req(orchestrator.req_fail(args.req, args.why))
    _farewell()


def cmd_req_reject(args):
    orchestrator.refuse_inside_worker()
    _print_req(orchestrator.req_reject(args.req, args.why))
    _farewell()


def cmd_req_cancel(args):
    orchestrator.refuse_inside_worker()
    actor = orchestrator.eureka_caller()[0]      # ancestry (while an Eureka pane lives), never env vars
    d = orchestrator.req_cancel(args.req, args.why, actor)
    _print_req(d)
    for line in orchestrator.req_cancel_lines(d["id"]):      # open plans' steps it settled: warnings only
        print(line)
    # the REQ is canceled first; then its own open tasks (a failure is a line, the cancel stands, exit 0)
    for line in orchestrator.abandon_req_tasks(config.load(), d["id"], args.why):
        print(line)


def cmd_req_ack(args):
    orchestrator.refuse_inside_worker()
    d = orchestrator.req_ack(args.req, task_id=None if args.none else args.task, why=args.why,
                             no_follow_up=args.no_follow_up)
    a = d["ack"]
    print(f"{d['id']} acked: " + (f"task {a['task']}" if a.get("task") else "none") + f": {a['why']}"
          + (f"; no follow-up: {a['no_follow_up']}" if a.get("no_follow_up") else ""))


def cmd_req_observe(args):
    orchestrator.refuse_inside_worker()
    line = orchestrator.req_observe(args.req, args.metric, args.value, task_id=args.task)
    print(json.dumps(line, ensure_ascii=False))


def cmd_req_list(args):
    rs = orchestrator.req_list(args.repo, open_only=args.open, mine=args.mine)
    if args.json:
        rs = [dict(r, title=req_titles.req_title(r)) for r in rs]
        print(json.dumps(rs, indent=2, ensure_ascii=False))
        return
    plans = req_plan.Plans()
    for r in rs:
        q = " ".join(str(r.get("question") or "").split())
        print(f"{r['id']} {r.get('state')} {r.get('kind')} {repoid_now.name(r)} "
              f"\"{q[:80]}\" · {plans.label(r)}" + (f" verdict {r['verdict']}" if r.get("verdict") else "")
              + (f" owner {r['owner']}" if r.get("owner") else "")
              + (f" ({eureka_sleep.text(r)})" if eureka_sleep.waits(r) else "")
              + (" (ack pending)" if r.get("state") in orchestrator.REQ_TERMINAL and not r.get("ack") else ""))
    if not rs:
        print("no REQs")


def cmd_req_show(args):
    if getattr(args, "file", None):
        ident = eureka_store.resolve_req(args.req)
        print(eureka_store.shown_text(ident, args.file), end="")
        return
    d = orchestrator.req_show(args.req)
    d["title"] = req_titles.req_title(d)
    d["usage"] = orchestrator.usage(d["id"])
    if args.json:
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return
    b = d.get("budget") or {}
    used = (f"budget {b.get('sessions')} sessions, {b.get('usd')} USD · used: sessions "
            f"{d['usage']['sessions']}/{b.get('sessions')} usd {d['usage']['usd']:.2f}/{float(b.get('usd') or 0):.2f}")
    if brief.on(args):
        print(brief.req_show(d, req_plan.label(d), eureka_sleep.text(d) if eureka_sleep.waits(d) else "", used))
        return
    print(f"{d['id']} {d['state']} · {d['kind']}{' (fast)' if d.get('fast') else ''} · {d['repo']}")
    if eureka_sleep.waits(d):
        print(eureka_sleep.text(d))
    print(req_plan.label(d))
    print(f"question: {d['question']}")
    print(f"decision: {d['decision']}")
    for k in ("owner", "goal", "from_task", "default", "verdict", "rule_sha256", "analysis_sha256"):
        if d.get(k):
            print(f"{k.replace('_', ' ')}: {d[k]}")
    print(f"base {d['base']} · {used}")
    if d.get("blocks"):
        print("blocks: " + ", ".join(d["blocks"]))
    if d.get("tasks"):
        print("tasks: " + ", ".join(d["tasks"]))
    if d.get("follow_up_of"):
        print(f"follow-up of: {d['follow_up_of']}")
    for line in orchestrator.req_arm_lines(d.get("next_arms")):
        print(line)
    if d.get("override"):
        print(f"override of {d['override'].get('suggested')}: {d['override'].get('why')}")
    for i, q in enumerate(d.get("input") or [], 1):
        print(f"question {i} ({q.get('at')}): {q.get('question')}\n  answer: {q.get('answer') or '(waiting)'}")
    if d.get("ack"):
        a = d["ack"]
        print(f"ack {a.get('at')}: " + (f"task {a['task']}" if a.get("task") else "none") + f": {a.get('why')}"
              + (f"; no follow-up: {a['no_follow_up']}" if a.get("no_follow_up") else ""))
    for h in d.get("history") or []:
        if h.get("bg"):          # a background run's change (`orch_reqbg.after`)
            print(f"  {h.get('at')} run {h.get('run')}: {h['bg']} by {h.get('by')} {h.get('why') or ''}".rstrip()
                  + (f" (Ve: \"{h['ve_words']}\")" if h.get("ve_words") else ""))
            continue
        print(f"  {h.get('at')} {h.get('from')} -> {h.get('to')} ({h.get('actor')}) {h.get('why') or ''}".rstrip())
    print(f"dir: {d['dir']} · files: {', '.join(d['files'])}")


def _owner(args):
    """`--owner X` -> X (an orchestrator identity, else exit 2); `--shared` or neither -> None (the shared Eureka)."""
    owner = None if getattr(args, "shared", False) else orch_ident.canon(getattr(args, "owner", None))
    if owner is not None and not orch_ident.valid(owner):
        raise UsageError(f"--owner {owner!r} is no orchestrator identity (app:NAME, NAME or <repo>/p<N>)")
    return owner


def cmd_eureka_open(args):
    orchestrator.refuse_inside_worker()
    owner, choice = _owner(args), getattr(args, "billing", None)
    old = real = pid = None
    if choice:          # before the open (a pane started now reads it), after its repo / owner checks (F3)
        from .orch_reqs import _pane_of
        real, pid = _pane_of(args.repo, owner)[:2]
        old = billing.eureka_set(real, pid, choice)
    try:
        out = orchestrator.eureka_open(config.load(), args.repo, owner=owner)
    except BaseException:
        if choice:      # a refused / failed open changes nothing: the pane's earlier choice back
            billing.eureka_set(real, pid, old or "config")
        raise
    print(out + (f" · billing {choice} (from the pane's next start)" if choice else ""))


def cmd_eureka_close(args):
    orchestrator.refuse_inside_worker()
    print(orchestrator.eureka_close(config.load(), args.repo, force=args.force, owner=_owner(args)))


def cmd_eureka_restart(args):
    orchestrator.refuse_inside_worker()
    print(orchestrator.eureka_restart(config.load(), args.repo, owner=_owner(args)))


def cmd_eureka_analyze(args):
    orchestrator.refuse_inside_worker()
    a = orchestrator.req_analyze(args.req, read_text_arg(args.runs, "runs"))
    if args.json:
        print(json.dumps(a, indent=2, ensure_ascii=False, sort_keys=True))
        return
    prim = a.get("primary") or {}
    print(f"primary {prim.get('metric')} vs baseline {prim.get('baseline')}")
    for arm, v in sorted((prim.get("vs") or {}).items()):
        print(f"  {arm}: pairs {v.get('pairs')} mean_diff {v.get('mean_diff')} ci {v.get('ci')} "
              f"improves {v.get('improves')} beyond_min_effect {v.get('beyond_min_effect')}")
    for g in a.get("guardrails") or []:
        print(f"  guardrail {g.get('metric')} {g.get('arm')}: regression {g.get('regression')} limit "
              f"{g.get('limit')} {'ok' if g.get('ok') else 'BREACHED'}")
    for r in a.get("reasons") or []:
        print(f"  - {r}")
    print(f"min_runs_ok {a.get('min_runs_ok')} · aa {a.get('aa')} · best_arm {a.get('best_arm')}")
    print(f"suggested_verdict: {a.get('suggested_verdict')}")
