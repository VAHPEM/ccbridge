# -*- coding: utf-8 -*-
"""CLI: `plan new/start/add/evidence/close/propose`, `graph` and `refresh-graphs`."""
from . import config, orchestrator, tasks
from .cli_base import read_text_arg, title_of


# --- plans: the orchestrator's own work, tracked like a beacon run ---------------------------------------
def cmd_plan_new(args):
    cfg = config.load()
    text = read_text_arg(args.checklist, "checklist") if args.checklist else None
    title = args.title or title_of(text or "", "plan")
    t, lines = orchestrator.create_plan(cfg, title, text, workdir=args.workdir, run=args.run, sets=args.set or [])
    print("\n".join(lines))
    print(f"  dossier {t.dir}")
    if text and t.p("checklist.md").exists():       # a new run: the warnings of its steps (never a refusal)
        for line in orchestrator.new_step_lines(t, orchestrator.split_checklist(text)[1]):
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


def cmd_refresh_graphs(args):
    """graph.json for every run dir that has a ledger but no graph.json (`--all`: every run dir), built from a
    copy of the ledger (`orchestrator.refresh_graphs`); one line per run made / failed, then a summary."""
    orchestrator.refuse_inside_worker()     # it writes graph.json into run dirs
    rows = orchestrator.refresh_graphs(config.load(), all_runs=args.all)
    for run, what, detail in rows:
        if what != "skipped" or args.verbose:
            print(f"{what:8} {run}" + (f": {detail}" if what != "made" else ""))
    n = {k: sum(1 for r in rows if r[1] == k) for k in ("made", "skipped", "failed")}
    print(f"made {n['made']}, skipped {n['skipped']}, failed {n['failed']}")
    return 1 if n["failed"] else 0


def cmd_plan_link(args):
    print(orchestrator.link_plan(args.plan, args.slot, args.task, clear=args.clear, why=args.why or ""))
    return 0


def cmd_plan_decide(args):
    print(orchestrator.plan_decide(config.load(), args.plan, args.step, req=args.req, no_req=args.no_req,
                                   build=args.build, why=args.why))
    return 0


def cmd_plan_decisions(args):
    print(orchestrator.decisions_table(config.load(), args.plan, md=args.md))
    return 0


def add_plan_parsers(psub):
    """`plan link`, `plan decide`, `plan decisions` (`cli_parser.build_parser` calls it, in help order)."""
    p = psub.add_parser("link", help="link a plan step P<n> to its worker task (the run board shows it), or --clear")
    p.add_argument("plan")
    p.add_argument("slot", metavar="P<n>")
    p.add_argument("task", nargs="?")
    p.add_argument("--clear", action="store_true", help="remove the step's link")
    p.add_argument("--why", help="logged in the plan's decisions.md")
    p.set_defaults(fn=cmd_plan_link)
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
