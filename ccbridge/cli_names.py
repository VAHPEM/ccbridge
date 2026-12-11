# -*- coding: utf-8 -*-
"""CLI: `rename <task-or-plan> "<title>"`, `names show <ref-or-id>`, `names backfill [--dry-run]` (short names:
`names.py`, store `names_store.py`)."""
from . import names, names_store, orchestrator, tasks


def cmd_rename(args):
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
    p = sub.add_parser("rename", help="set a task's or plan's display title (a plan's short title, once settled)")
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
