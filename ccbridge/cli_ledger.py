# -*- coding: utf-8 -*-
"""CLI: the orchestrator's ledger commands (`questions`, `answer`, `verify`, `problems`, `accept`,
`reject`, `problem add|set-verify`, `pick`, `reopen`, `lead`)."""
from . import config, mast_taint, orchestrator, tasks
from .cli_base import UsageError


# --- the orchestrator's answers -------------------------------------------------------------------
def cmd_questions(args):
    cfg = config.load()
    ts = [tasks.resolve(args.task)] if args.task else [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL]
    if not ts:
        print("no open tasks")
    for t in ts:
        try:
            print(mast_taint.mark_task_text(t, orchestrator.questions_text(cfg, t)))   # --mast: marked
        except Exception as e:  # noqa: BLE001
            print(f"task {t.id}: ledger not readable ({e})")
    return 0


def cmd_answer(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    s = orchestrator.ledger_state(cfg, t)
    q = next((q for q in s["questions"] if int(q["id"]) == args.qid), None)
    if q is None:
        raise UsageError(f"question #{args.qid} is not open in task {t.id}")
    r = orchestrator.ledger_op(cfg, t, "answer", qid=args.qid, text=args.text)
    t.log_decision(f"answer #{args.qid}", q.get("node_id") or "", f"Q ({q['kind']}): {q['question']}\nA: {args.text}",
                   args.why)
    print(f"answered #{args.qid} in {t.id}" + (f"; reopened {', '.join(r.get('reopened') or [])}"
                                               if isinstance(r, dict) and r.get("reopened") else ""))
    return 0


def cmd_verify(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    accept = args.reject is None
    note = args.note or ("verified by the orchestrator" if accept else args.reject)
    orchestrator.ledger_op(cfg, t, "verify", problem=args.problem, accept=accept, note=note)
    t.log_decision("verify" if accept else "reject", args.problem, note, args.why)
    print(f"{args.problem} {'accepted' if accept else 'rejected'} in {t.id}")
    return 0


def cmd_problems(args):
    cfg = config.load()
    ts = [tasks.resolve(args.task)] if args.task else [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL]
    if not ts:
        print("no open tasks")
    for t in ts:
        try:
            print(mast_taint.mark_task_text(t, orchestrator.problems_text(cfg, t)))   # --mast: marked
        except Exception as e:  # noqa: BLE001
            print(f"task {t.id}: ledger not readable ({e})")
    return 0


def cmd_review_problem(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    accept = args.review == "accept"
    orchestrator.review_problem(cfg, t, args.problem, accept, args.why)
    print(f"{args.problem} {'accepted: it is part of the run' if accept else 'rejected'} in {t.id}"
          + (f"; `ccbridge task continue {t.id}` if the worker has stopped" if accept and t.status() != "running" else ""))
    return 0


def cmd_problem_add(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    _r, lines = orchestrator.add_problem(cfg, t, args.title, args.rationale, verify=args.verify,
                                         allow_passing=args.allow_passing, why=args.why)
    print("\n".join(lines))
    print(f"logged in {t.p('decisions.md')}"
          + (f"; `ccbridge task continue {t.id} --note ...` hands it to the worker"
             if t.data.get("mode") != "plan" and t.status() != "running" else ""))
    return 0


def cmd_problem_set_verify(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.set_verify(cfg, t, args.problem, args.cmd, allow_passing=args.allow_passing,
                                            why=args.why)))
    return 0


def cmd_pick(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    orchestrator.ledger_op(cfg, t, "pick", node=args.node)
    t.log_decision("pick", args.node, f"{args.node} goes next", args.why)
    print(f"{args.node} picked in {t.id}")
    return 0


def cmd_reopen(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    orchestrator.ledger_op(cfg, t, "reopen", node=args.node, note=args.note or "")
    t.log_decision("reopen", args.node, args.note or "", args.why)
    print(f"{args.node} reopened in {t.id}")
    return 0


def cmd_lead(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    nid = orchestrator.ledger_op(cfg, t, "add", parent=args.parent, title=args.title, rationale=args.rationale or "",
                                 kind=args.kind or "")
    if args.pick:
        orchestrator.ledger_op(cfg, t, "pick", node=nid)
    t.log_decision("lead", nid, f"{args.title}" + (f"\n{args.rationale}" if args.rationale else ""), args.why)
    print(f"added {nid} under {args.parent} in {t.id}" + (" and picked it" if args.pick else ""))
    return 0
