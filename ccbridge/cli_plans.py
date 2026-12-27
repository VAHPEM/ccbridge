# -*- coding: utf-8 -*-
"""CLI: `plan new/start/add/evidence/close/propose`, and `graph`."""
from . import cli_names, config, orchestrator, plan_own, plan_ties, tasks
from .plan_ties import add_args as add_step_args  # noqa: F401 - `task new` (cli_parser)
from .cli_base import UsageError, read_text_arg, title_of


# --- plans: the orchestrator's own work, tracked like a beacon run ---------------------------------------
def cmd_plan_new(args):
    cfg = config.load()
    text = read_text_arg(args.checklist, "checklist") if args.checklist else None
    title = args.title or title_of(text or "", "plan")
    t, lines = orchestrator.create_plan(cfg, title, text, workdir=args.workdir, run=args.run, sets=args.set or [],
                                       goal=getattr(args, "goal", None))
    print("\n".join(lines))
    print(f"  dossier {t.dir}")
    print(cli_names.line(t))
    if text and t.read("checklist.md", None) is not None:       # a new run: the warnings of its steps (never a refusal)
        for line in orchestrator.new_step_lines(t, orchestrator.split_checklist(text)[1]):
            print(line)
    for line in plan_own.hint(t, plan_ties.rows(cfg, t)):
        print(line)
    return 0


def _ledger(args, op, **kw):
    cfg = config.load()
    t = tasks.resolve(args.task)
    return t, orchestrator.ledger_op(cfg, t, op, **kw)


def cmd_plan_start(args):
    _ledger(args, "start", node=args.node)
    print(f"{args.node} in progress")
    return 0


def cmd_plan_add(args):
    _, nid = _ledger(args, "add", parent=args.parent, title=args.title, rationale=args.rationale or "",
                     kind=args.kind or "")
    print(f"added {nid}")
    return 0


def cmd_plan_evidence(args):
    content = read_text_arg(args.content_file, "content") if args.content_file else args.content
    _, r = _ledger(args, "evidence", node=args.node, summary=args.summary, content=content, ref=args.ref or "",
                   kind=args.kind)
    r = r if isinstance(r, dict) else {"id": r}
    print(f"evidence #{r.get('id')} on {args.node}"
          + (f" (same content as #{r['duplicate_of']}: does not count as new)" if r.get("duplicate_of") else ""))
    return 0


def cmd_plan_close(args):
    _ledger(args, "status", node=args.node, status=args.status, reason=args.reason or "",
            assumption=args.assumption or "", evidence=args.evidence or [])
    print(f"{args.node} -> {args.status}")
    return 0


def cmd_plan_propose(args):
    _, r = _ledger(args, "propose", problem=args.problem, candidate=args.candidate, evidence=args.evidence,
                   summary=args.summary or "")
    r = r or {}
    print(f"{args.problem}: {r.get('status')}" + (f" · {stream_one_line(r.get('detail'))}" if r.get("detail") else ""))
    return 0 if r.get("status") in ("done", "pending_verification") else 1


def stream_one_line(text, n=600):
    from . import stream
    return stream.one_line(text, n)


def cmd_graph(args):
    orchestrator.refuse_inside_worker()     # it writes task.json and may stop / start the graph server
    cfg = config.load()
    t = tasks.resolve(args.task)
    url = orchestrator.write_graph(cfg, t)
    if not url:
        print(f"task {t.id} has no beacon run yet")
        return 1
    t.update(graph_url=url)
    print(f"run board: {url}")
    return 0


def cmd_plan_link(args):
    print(orchestrator.link_plan(args.plan, args.slot, args.task, clear=args.clear, why=args.why or ""))
    return 0


def cmd_plan_done(args):
    ok, line = orchestrator.plan_done(config.load(), args.plan, args.step, args.why)
    print(line)
    return 0 if ok else 1


def cmd_plan_decide(args):
    print(orchestrator.plan_decide(config.load(), args.plan, args.step, req=args.req, no_req=args.no_req,
                                   build=args.build, why=args.why))
    return 0


def cmd_plan_decisions(args):
    print(orchestrator.decisions_table(config.load(), args.plan, md=args.md))
    return 0


def cmd_plan_priority(args):
    print(orchestrator.plan_priority(args.plan, args.level, args.ve_words))
    return 0


def cmd_plan_show(args):
    if args.models:
        from . import orch_adopt
        print("\n".join(orch_adopt.model_lines(args.plan)))
        return
    print("\n".join(orchestrator.plan_show_lines(args.plan)))
    return 0


def cmd_plan_adopt(args):
    print("\n".join(orchestrator.plan_adopt(args.plan, args.why)))
    return 0


def cmd_plan_give(args):
    print("\n".join(orchestrator.plan_give(args.plan, args.person, args.why)))
    return 0


def cmd_plan_take(args):
    from . import orch_take
    print("\n".join(orch_take.take(config.load(), dry_run=args.dry_run)))
    return 0


def cmd_plan_refuse(args):
    from . import orch_take
    print("\n".join(orch_take.refuse(config.load(), args.ref, args.why, clear=args.clear)))
    return 0


def cmd_plan_keep(args):
    from . import orch_take
    print("\n".join(orch_take.keep(args.plan, args.why, clear=args.clear)))
    return 0


def cmd_plan_next(args):
    print("\n".join(orchestrator.plan_next(args.plan, args.text)))
    return 0


def cmd_plan_orphans(args):
    from .orch_handoff import orphan_line
    found = orchestrator.handoff_orphans()
    print("\n".join(orphan_line(o) for o in found) if found else "no orphan plan")
    return 0


def cmd_plan_handoff(args):
    from .orch_base import refuse_inside_worker
    refuse_inside_worker()
    if args.mine:
        from . import orch_give
        if args.back and args.note_file:
            raise UsageError("--back takes no --note-file: it starts no pane")
        if args.back:
            lines = orch_give.back(args.plan, dry_run=args.dry_run)
        else:
            try:
                note = read_text_arg(args.note_file, "note") if args.note_file else None
            except UnicodeDecodeError:
                raise UsageError(f"the note {args.note_file} is not UTF-8 text")
            lines = orch_give.mine(args.plan, note=note, dry_run=args.dry_run)
        print("\n".join(lines))
        return 0
    if len(args.plan) > 1 or args.note_file or args.back:
        raise UsageError("several plans, --note-file and --back go with --mine")
    r = orchestrator.plan_handoff(args.plan[0], "cli", dry_run=args.dry_run)
    print(f"plan {r['plan']}: {r['why']}")
    return 0 if r["ok"] else (2 if r["why"].startswith("refused") else 1)


def add_plan_parsers(psub):
    """`plan link`, `done`, `decide`, `decisions`, `priority`, `show`, `adopt`, `next`, `orphans`, `handoff`
    (`cli_parser.build_parser` calls it, in help order)."""
    p = psub.add_parser("link", help="tie one more task to a plan step P<n> (the step closes when all its tasks are finished), or --clear")
    p.add_argument("plan")
    p.add_argument("slot", metavar="P<n>")
    p.add_argument("task", nargs="?")
    p.add_argument("--clear", action="store_true", help="remove the task's link, without TASK all of the step")
    p.add_argument("--why", help="logged in the plan's decisions.md")
    p.set_defaults(fn=cmd_plan_link)
    p = psub.add_parser("done", help="close a step that no task closes: evidence, proposal (its `verify:` runs) and acceptance in one")
    p.add_argument("plan")
    p.add_argument("step", metavar="P<n>")
    p.add_argument("--why", required=True, help="what was checked (at least 8 characters): the evidence")
    p.set_defaults(fn=cmd_plan_done)
    p = psub.add_parser("decide", help="set or replace a plan step's decision marker (Eureka REQ, no-req, build)")
    p.add_argument("plan")
    p.add_argument("step", metavar="P<n>")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--req", metavar="REQ-<n>", help="Eureka's REQ settles this step's decision")
    g.add_argument("--no-req", metavar="REASON", help="a decision taken without Eureka, and why")
    g.add_argument("--build", action="store_true", help="not a decision (silences the warning)")
    p.add_argument("--why", required=True, help="logged in the plan's decisions.md")
    p.set_defaults(fn=cmd_plan_decide)
    p = psub.add_parser("decisions", help="each plan step's decision marker, its REQ's state, warnings (read-only)")
    p.add_argument("plan")
    p.add_argument("--md", action="store_true", help="a Markdown table (for the final report)")
    p.set_defaults(fn=cmd_plan_decisions)
    p = psub.add_parser("priority", help="set a plan's priority (the arbiter's order for its tasks; Ve's words)")
    p.add_argument("plan")
    p.add_argument("level", choices=("high", "normal", "low"))
    p.add_argument("--ve-words", help="Ve's own words asking for it (required, at least 8 characters)")
    p.set_defaults(fn=cmd_plan_priority)
    p = psub.add_parser("show", help="a plan's owner (and how it is known), orphan state, next action, open tasks")
    p.add_argument("plan")
    p.add_argument("--models", action="store_true", help="instead: model and reason of every task and review (for the final report)")
    p.set_defaults(fn=cmd_plan_show)
    p = psub.add_parser("adopt", help="take over an orphan plan of your repo and its open tasks (README \"Orphan "
                        "plans and adopt\")")
    p.add_argument("plan")
    p.add_argument("--why", required=True, help="logged in the plan's decisions.md (at least 8 characters)")
    p.set_defaults(fn=cmd_plan_adopt)
    p = psub.add_parser("give", help="give your open plan, with its open tasks and reviews, to another person")
    p.add_argument("plan")
    p.add_argument("person", help="a person's id (any orchestrator of theirs then adopts it) or a name of theirs, like ana:app:x")
    p.add_argument("--why", help="told to the new owner, logged in decisions.md")
    p.set_defaults(fn=cmd_plan_give)
    p = psub.add_parser("take", help="a free pane (1-6) goes on with the next plan or locked goal of its repository "
                        "(README \"A free pane takes the next plan\")")
    p.add_argument("--dry-run", action="store_true", help="list the candidates in order and what was left out, each with "
                   "its reason; change nothing")
    p.set_defaults(fn=cmd_plan_take)
    p = psub.add_parser("refuse", help="this pane gives a plan or goal back and is not offered it again, other panes only "
                        "once it changed: for one that only waits for Ve")
    p.add_argument("ref", metavar="PLAN|GOAL")
    p.add_argument("--why", help="kept in the Log, where Ve sees it (at least 8 characters)")
    p.add_argument("--clear", action="store_true", help="its owner or Ve: free panes are offered it again")
    p.set_defaults(fn=cmd_plan_refuse)
    p = psub.add_parser("keep", help="your plan stays with you: no free pane takes it though nothing runs in it")
    p.add_argument("plan")
    p.add_argument("--why", help="why it stays (at least 8 characters)")
    p.add_argument("--clear", action="store_true", help="a free pane may take it again")
    p.set_defaults(fn=cmd_plan_keep)
    p = psub.add_parser("next", help="set the plan's next action (one line, at most 300 characters): what to do next")
    p.add_argument("plan")
    p.add_argument("text")
    p.set_defaults(fn=cmd_plan_next)
    p = psub.add_parser("orphans", help="every orphan plan, all repos; `suggested`: its owner is a pane "
                        "orchestrator whose pane is gone (read-only)")
    p.set_defaults(fn=cmd_plan_orphans)
    p = psub.add_parser("handoff", help="start a NEW Claude Code pane (in a free slot 1-5 of the plan's repo) that "
                        "adopts an orphan plan and runs it to its end; --mine: your own plans, now")
    p.add_argument("plan", nargs="+")
    p.add_argument("--mine", action="store_true", help="hand over plans you own (Ve in a plain shell: anybody's), all of "
                   "one repo, to one new pane; you stay the owner until it has adopted them")
    p.add_argument("--note-file", metavar="F", help="with --mine: a note for the pane (at most 4,000 characters; - for "
                   "stdin)")
    p.add_argument("--back", action="store_true", help="with --mine, Ve only: give the plans back to the owner before, "
                   "at once; starts no pane")
    p.add_argument("--dry-run", action="store_true", help="check, name the slot (--mine: and what would move); start nothing")
    p.set_defaults(fn=cmd_plan_handoff)
