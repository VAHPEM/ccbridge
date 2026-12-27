# -*- coding: utf-8 -*-
"""CLI: `review new` / `apply` / `skip`, the independent review loop (`orch_review`, `review_need`); `task round` (`orch_round`)."""
from . import billing, config, model_table, orchestrator, tasks
from .cli_base import UsageError, read_text_arg


def cmd_review_new(args):
    orchestrator.refuse_inside_worker()
    model, why = model_table.required(args)
    if args.focus and args.focus_file:
        raise UsageError("give --focus or --focus-file, not both")
    try:
        config.check_model(model)
    except ValueError as e:
        raise UsageError(f"--model: {e}")
    focus = read_text_arg(args.focus_file, "focus") if args.focus_file else (args.focus or "")
    cfg = config.load()
    impl = tasks.resolve(args.task)
    since = tasks.resolve(args.since_review) if args.since_review else None
    d = impl.data   # API never for a review of untrusted work, nor when config gives its workers Chrome: nothing exists
    try:
        billing.check(getattr(args, "billing", None), mast=bool(d.get("mast")), labhand=billing.lab(d),
                      holds=d.get("holds") or (), cfg=cfg, what="review new --billing api")
    except billing.Refused as e:
        raise UsageError(f"{e}; nothing was created")
    billing.tell(getattr(args, "billing", None))
    choice = getattr(args, "billing", None)
    if choice is None and billing.untrusted(d):     # round 4 F1: config api_billing never reaches such a review
        choice = billing.SUB
    t, lines = orchestrator.review_new(cfg, impl, focus=focus, tests=(args.tests or "").split(), model=model, model_why=why,
                                       window=not args.no_window, base=args.base or "", since_review=since,
                                       billing=choice)
    print("\n".join(lines))
    print(f"  dossier {t.dir}")
    print(f"  run board: {orchestrator.board_open(cfg, t.id)}")
    return 0


def cmd_review_apply(args):
    orchestrator.refuse_inside_worker()
    skips, whys = list(args.skip or []), list(args.why or [])
    if len(skips) != len(whys):
        raise UsageError("each --skip F<n> needs its own --why \"...\" (one --why per --skip, in order)")
    if len(set(skips)) != len(skips):
        raise UsageError("a finding is named twice in --skip")
    cfg = config.load()
    impl, rev = tasks.resolve(args.task), tasks.resolve(args.review)
    print("\n".join(orchestrator.review_apply(cfg, impl, rev, dict(zip(skips, whys)), window=not args.no_window)))
    return 0


def cmd_review_skip(args):
    orchestrator.refuse_inside_worker()
    print("\n".join(orchestrator.review_skip(config.load(), tasks.resolve(args.task), args.why)))
    return 0


def cmd_task_round(args):
    orchestrator.refuse_inside_worker()
    t = tasks.resolve(args.task)
    print("\n".join(orchestrator.task_round(t, read_text_arg(args.file, "note"), args.title)))
    return 0


def add_round(tsub):
    p = tsub.add_parser("round", help="append a text as `## Round <n>` to the task's spec (its worker and its reviewer read it)")
    p.add_argument("task")
    p.add_argument("--file", required=True, metavar="F", help="the note, without a heading ('-' = stdin)")
    p.add_argument("--title", help="words behind the number in the heading")
    p.set_defaults(fn=cmd_task_round)


def add_review_parsers(sub, tsub):
    add_round(tsub)
    pr = sub.add_parser("review", help="the independent review loop: start a review of a task, apply its findings")
    rsub = pr.add_subparsers(dest="review_cmd", required=True)
    p = rsub.add_parser("new", help="create and start the review task of IMPL (fresh context, own worktree, the "
                                    "findings contract in its spec and checklist)")
    p.add_argument("task", help="the implementer's task id")
    p.add_argument("--focus", help="what the reviewer hunts for")
    p.add_argument("--focus-file", help="the focus text from a file ('-' = stdin)")
    p.add_argument("--tests", help="related tests, space separated (\"tests/a.py tests/b.py\")")
    model_table.add_args(p, "the reviewer's model: opus for a risk diff, or in doubt; else sonnet or opus")
    p.add_argument("--no-window", action="store_true", help="no viewer window")
    billing.add_arg(p, "the review's jobs")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--base", metavar="COMMIT", help="review the joined change from COMMIT (an ancestor of IMPL's "
                                                    "HEAD, e.g. the wave's start on main) to IMPL's tree")
    g.add_argument("--since-review", metavar="REV", help="review only the fix round: IMPL's tree now vs review REV's "
                                                         "pre-review snapshot (the full diff as context)")
    p.set_defaults(fn=cmd_review_new)
    p = rsub.add_parser("skip", help="record that IMPL's current tree needs no independent review (silences the "
                                     "review-needed warning until a later change meets the threshold again)")
    p.add_argument("task", help="the implementer's task id")
    p.add_argument("--why", required=True, help="why no review (at least 8 characters)")
    p.set_defaults(fn=cmd_review_skip)
    p = rsub.add_parser("apply", help="turn the review's reproduced findings into IMPL's problems, append ## Round "
                                      "N, continue IMPL, finish the review (--no-commit)")
    p.add_argument("task", help="the implementer's task id")
    p.add_argument("--review", required=True, help="the review task id")
    p.add_argument("--skip", action="append", metavar="F<n>", help="a finding not to apply (needs its --why)")
    p.add_argument("--why", action="append", help="why the --skip before it is skipped")
    p.add_argument("--no-window", action="store_true", help="no viewer window for the continued task")
    p.set_defaults(fn=cmd_review_apply)
