# -*- coding: utf-8 -*-
"""CLI: `rename <task-or-plan> "<title>"`, `names show <ref-or-id>`, `names backfill [--dry-run]` (short names:
`names.py`, store `names_store.py`)."""
import re

from .cli_base import UsageError
from . import names, names_store, orchestrator, req_titles, tasks


def _rename_req(args):
    from . import eureka_store
    orchestrator.refuse_inside_worker()
    try:
        rid = req_titles.find_req(args.task)
        title = req_titles.check_title(args.title)
        eureka_store.update_req(rid, lambda d: d.update(title=title))
    except LookupError as e:
        raise UsageError(str(e))
    print(f"{rid}: {title}")
    return 0


def cmd_rename(args):
    if re.fullmatch(r"(?:[^:\s]+:)?req-\d+", (args.task or "").strip(), re.IGNORECASE):
        return _rename_req(args)
    t = tasks.resolve(args.task)        # a short ref is already an id (`cli_base.resolve_refs`)
    print("\n".join(orchestrator.rename_dossier(t, args.title, why=args.why or "")))
    return 0


def cmd_names(args):
    if args.op == "show":
        t = tasks.resolve(args.task)
        print(f"id     {t.id}\nref    {names.ref(t.id)}\nlabel  {names.label(t.id, repo=True)}")
        return 0
    if not args.dry_run:
        orchestrator.refuse_inside_worker()
    new, kept = names_store.backfill(dry_run=args.dry_run)
    reqs = req_titles.backfill(dry_run=args.dry_run)
    if reqs:
        print(f"{'would title' if args.dry_run else 'titled'} {len(reqs)} REQ(s): {', '.join(reqs)}")
    for tid in new:
        print(f"  {tid}  {names.label(tid, repo=True) if not args.dry_run else ''}".rstrip())
    print(f"{'would number' if args.dry_run else 'numbered'} {len(new)}; {kept} already numbered or skipped"
          + (" (dry run: nothing written)" if args.dry_run else ""))
    return 0


def line(t):
    """`plan new` / `task new`: the new dossier's short name."""
    return f"  name {names.ref(t.id)} · {names.label(t.id, repo=True)}"


def add_parser(sub):
    """`rename` and `names show|backfill` (`cli_parser.build_parser` calls it)."""
    p = sub.add_parser("rename", help="set a task's, plan's or REQ's (REQ-<n>, <repo>:REQ-<n>) display title (a plan's short title, once settled)")
    p.add_argument("task", help="task or plan: id or short name (P3, P3.T2, ccbridge:P3)")
    p.add_argument("title")
    p.add_argument("--why", help="logged in its decisions.md")
    p.set_defaults(fn=cmd_rename)
    p = sub.add_parser("names", help="short names P<n> / T<n>: show one, or backfill the existing dossiers")
    s = p.add_subparsers(dest="op", required=True)
    s.add_parser("show", help="id, short ref and label of a task or plan").add_argument("task")
    s.add_parser("backfill", help="number every plan and task not numbered yet, by creation time (touches only "
                 "the names store)").add_argument("--dry-run", action="store_true", help="print, write nothing")
    p.set_defaults(fn=cmd_names)
