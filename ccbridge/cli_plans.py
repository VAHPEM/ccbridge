# -*- coding: utf-8 -*-
"""CLI: `plan new/start/add/evidence/close/propose` and `graph`."""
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
    url = orchestrator.write_graph(cfg, t.data.get("beacon_run") or "")
    if not url:
        print(f"task {t.id} has no beacon run yet")
        return 1
    t.update(graph_url=url)
    print(url)
    print(f"board {orchestrator.board_url(cfg, t.id)}")
    return 0


def cmd_plan_link(args):
    print(orchestrator.link_plan(args.plan, args.slot, args.task, clear=args.clear, why=args.why or ""))
    return 0
