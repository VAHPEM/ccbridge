# -*- coding: utf-8 -*-
"""CLI: the orchestrator's ledger commands (`questions`, `answer`, `verify`, `problems`, `accept`,
`reject`, `problem add|set-verify`, `pick`, `reopen`, `lead`)."""
import re

from . import brief, config, orch_problems, orchestrator, store_freeze, tasks, untrusted, workercheck   # orch_problems: reject_note (not re-exported)
from .cli_base import UsageError
from .orch_base import OperationFailed, OrchestratorError


def _unsure(t, op, pid, e, why):
    """The ledger call `op` broke off with `e`: unless beacon refused it, it may have been made, so decisions.md says it."""
    if isinstance(e, OrchestratorError) and not isinstance(e, OperationFailed):
        return
    from .orch_trigger import UNSURE
    t.log_decision(f"{op} {UNSURE}", pid, f"the ledger call broke off, it may or may not have been made: "
                   f"{' '.join(str(e).split())[:300] or type(e).__name__}", why)


# --- the orchestrator's answers -------------------------------------------------------------------
def _print_marked(args, read):
    """questions / problems: each task's ledger text, a --mast task's marked by the Mast plugin. A task whose text
    cannot be marked (plugin absent / broken, the hook raised) is refused, none of its text shown: exit 2."""
    cfg = config.load()
    ts = [tasks.resolve(args.task)] if args.task else [t for t in tasks.all_tasks() if t.status() not in tasks.FINAL]
    if not ts:
        print("no open tasks")
    refused, idle, short = [], 0, getattr(args, "short", False)
    for t in ts:
        try:
            text = read(cfg, t)
        except Exception as e:  # noqa: BLE001
            print(f"task {t.id}: ledger not readable ({e})")
            continue
        try:
            shown = untrusted.task_text(t, text)   # --mast: marked
        except untrusted.MastRefused as e:
            refused.append(f"task {t.id}: {e}")
            continue
        if short and not args.task and brief.quiet(text):
            idle += 1
            continue
        # ids are cut in an unmarked text only: a marked one is the plugin's
        print(brief.ids(shown, brief.known_ids()) if short and shown == text else shown)
    if idle:
        print(f"{idle} task(s) with no open question and nothing to verify (`ccbridge questions --full`)")
    if refused:
        raise UsageError("\n".join(refused))
    return 0


def cmd_questions(args):
    def read(cfg, t):
        text = orchestrator.questions_text(cfg, t)
        if "\n  #" in text:                       # an open question's line
            args.rule_steps = ("questions",)
        return text
    args.short = brief.on(args)
    return _print_marked(args, read)


@store_freeze.whole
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


@store_freeze.whole
def cmd_verify(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    accept = args.reject is None
    if accept and any(getattr(args, n, None) for n in ("failing_test", "expected", "actual", "repro")):
        raise UsageError("--failing-test, --expected, --actual and --repro go with --reject")
    if accept:
        note = args.note or "verified by the orchestrator"
    else:       # the reason first (a handoff task: the coach's `handoff reject` text), then --note: both kept
        if "handoff" in (t.data.get("features") or []):
            _refuse_not_pending(cfg, t, args.problem)      # the coach's record only for a reject beacon takes
        note, lines = orch_problems.reject_note(cfg, t, args.problem, args.reject, args)
        note += f"\n\n{args.note}" if args.note else ""
        for ln in lines:
            print(ln)
    try:
        orchestrator.ledger_op(cfg, t, "verify", problem=args.problem, accept=accept, note=note)
    except BaseException as e:
        if accept:
            _unsure(t, "verify", args.problem, e, args.why)
        else:
            _drop_record(cfg, t, note)
        raise
    t.log_decision("verify" if accept else "reject", args.problem, note, args.why)
    print(f"{args.problem} {'accepted' if accept else 'rejected'} in {t.id}")
    return 0


def _refuse_not_pending(cfg, t, pid):
    """A handoff task's reject: refused (nothing recorded) unless `pid` is pending verification, as beacon requires."""
    try:
        pend = [p.get("id") for p in orchestrator.ledger_state(cfg, t).get("pending") or []]
    except Exception as e:  # noqa: BLE001 - LedgerOpError, OrchestratorError: no reject without the ledger
        raise OrchestratorError(f"verify refused: the ledger of {t.id} could not be read ({e}); nothing was recorded")
    if pid not in pend:
        raise OrchestratorError(f"verify refused: {pid} is not pending verification in {t.id} (pending: "
                                f"{', '.join(pend) or 'none'}); nothing was recorded")


def _drop_record(cfg, t, note):
    """The ledger refused a reject after the coach recorded it: remove that record (`full record: PATH`, in the
    task's handoff folder only) and its diff, so `handoff status` never shows a rejection that did not happen."""
    import os
    rec = next((ln.split(":", 1)[1].strip() for ln in note.splitlines() if ln.startswith("full record:")), "")
    d = os.path.realpath(os.path.join(config.coach(cfg)["home"], "handoff", t.id))
    if rec.endswith(".json") and os.path.dirname(os.path.realpath(rec)) == d:
        for p in (rec, rec[:-5] + ".diff"):
            try:
                os.unlink(p)
            except OSError:
                pass


def cmd_problems(args):
    return _print_marked(args, orchestrator.problems_text)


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
    print(f"logged in {t.where('decisions.md')}"
          + (f"; `ccbridge task continue {t.id} --note ...` hands it to the worker"
             if t.data.get("mode") != "plan" and t.status() != "running" else ""))
    if t.data.get("mode") == "plan" and isinstance(_r, dict) and _r.get("id"):     # warnings, never a refusal
        for line in orchestrator.new_step_lines(t, [{"id": _r["id"], "title": args.title, "note": args.rationale}]):
            print(line)
    return 0


def cmd_problem_set_verify(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    if args.proposed and not re.fullmatch(r"[0-9]{1,9}", args.cmd):
        raise UsageError("--proposed takes the number of the worker's question, not a command")
    cmd = workercheck.proposed(cfg, t, args.problem, int(args.cmd)) if args.proposed else args.cmd
    print("\n".join(orchestrator.set_verify(cfg, t, args.problem, cmd, allow_passing=args.allow_passing, why=args.why)))
    if args.proposed:
        print(f"now tell the worker: `ccbridge answer {t.id} {args.cmd} 'accepted as the check of {args.problem}' --why ...`")
    return 0


@store_freeze.whole
def cmd_pick(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    orchestrator.ledger_op(cfg, t, "pick", node=args.node)
    t.log_decision("pick", args.node, f"{args.node} goes next", args.why)
    print(f"{args.node} picked in {t.id}")
    return 0


@store_freeze.whole
def cmd_reopen(args):
    cfg = config.load()
    t = tasks.resolve(args.task)
    try:
        orchestrator.ledger_op(cfg, t, "reopen", node=args.node, note=args.note or "")
    except BaseException as e:
        _unsure(t, "reopen", args.node, e, args.why)
        raise
    t.log_decision("reopen", args.node, args.note or "", args.why)
    print(f"{args.node} reopened in {t.id}")
    return 0


@store_freeze.whole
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
