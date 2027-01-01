# -*- coding: utf-8 -*-
"""CLI: `resources`, `board`, `tick` (and `_tick_baseline`), `recover` (and `stop-all` / `restart-all`'s parsers)."""
import argparse
import time

from . import askq_mark, askq_wait, boardrows, brief, config, jobs, orch_quiet, orchestrator, resources, store_public, tasks, watch_round
from .cli_base import EXIT_RUNNING


def cmd_resources(args):
    print(store_public.held() or resources.report())
    return 0


def add_board_parsers(sub):
    """`board` and `tick` (`build_parser`). Default: only what the reader can act on (`orch_quiet`)."""
    p = sub.add_parser("board", help="every task and job, and what needs the orchestrator")
    p.add_argument("--done", type=int, default=3, help="also list the last N finished tasks (default: those of the "
                   f"last {orch_quiet.DONE_RECENT_MIN} min, at most {orch_quiet.DONE_MAX})")
    p.add_argument("--all", action="store_true", help="the full board: merge_done items, other orchestrators' items, "
                   "every finished row asked for")
    p.add_argument("--full", action="store_true", help="the whole output")
    p.set_defaults(fn=cmd_board)
    p = sub.add_parser("tick", help="start queued tasks; wait until something needs the orchestrator")
    p.add_argument("--wait", type=float, default=0, metavar="SECONDS")
    p.add_argument("--interval", type=float, default=15)
    p.add_argument("--no-window", action="store_true", help="accepted, does nothing")
    p.add_argument("--rows", "--all", dest="rows", action="store_true",
                   help="the old full output: task rows (`board` has them) and every NEEDS YOU item")
    p.add_argument("--full", action="store_true", help="the whole output")
    p.set_defaults(fn=cmd_tick)


def cmd_board(args):
    with watch_round.one(), boardrows.page(True):             # one `ps`, one read of each file and as many questions, whatever the number of panes and tasks
        return _board(args)


def _board(args):
    from . import cli_pause, stopall
    with orch_quiet.view(quiet=not getattr(args, "all", False)):
        text, _ = orchestrator.board(config.load(), include_done=args.done)
    short = not getattr(args, "all", False) and brief.on(args)
    if short:
        text = _short(config.load(), text)
    halt = stopall.line() or cli_pause.line_with_count()               # Stop all / a pause: one line first
    if short:                                   # a refused or used-up API key: only a person can mend it
        from . import api_rest
        halt = "\n".join(filter(None, (halt, api_rest.line())))
    print(halt + "\n\n" + text if halt else text)
    print(_orch_line())
    for line in askq_wait.lines(orchestrator.orch_identity()):
        print(line)
    from . import termwait
    for line in termwait.no_watch_lines():      # a pane nothing wakes: said at the pane, no item of anybody's
        print(line)
    _handed_lines()
    if short:
        print("(API billing left out: `ccbridge board --full`)")
        return 0
    try:                                # API spend (`billing`): today and 7 days, never the key
        from . import billing
        print(billing.line(config.load()))
    except Exception as e:  # noqa: BLE001 - the board itself was printed
        print(f"API billing: could not read ({type(e).__name__}: {e})")
    return 0


def _short(cfg, text):
    """The board's text in short: rows of the caller's own tasks and plans (and of nobody's)."""
    try:
        owners = orch_quiet.Owners(orchestrator.orch_identity(), cfg)
        ts = tasks.all_tasks()
    except Exception:  # noqa: BLE001 - who is calling is unknown: today's text
        return text
    own = set()
    for t in ts:
        try:
            if owners.whose(t) == "other":
                continue
        except Exception:  # noqa: BLE001 - an owner we cannot read: show the row
            pass
        own.add(t.id)
    return brief.board(text, own, [t.id for t in ts])


def _orch_line():
    """The board's `orchestrators:` line (who is active, my unread count); a failure is one line, not the board's."""
    try:
        return orchestrator.orch_summary(orchestrator.orch_identity())
    except Exception as e:  # noqa: BLE001 - the board itself was printed
        return f"orchestrators: could not read ({type(e).__name__}: {e})"


def _handed_lines():
    """The plans the caller handed to a pane (`plan handoff --mine`): to whom."""
    try:
        from . import orch_give
        for line in orch_give.board_lines(orchestrator.orch_identity()):
            print(line)
    except Exception as e:  # noqa: BLE001 - the board itself was printed
        print(f"handed over: could not read ({type(e).__name__}: {e})")


def _msg_block(me):
    """`tick`'s first lines: the unread count, urgent messages in full, then a `reply needed:` line per collision
    thread still waiting for `me`'s answer, and one per answer of Ve that `me` has not taken (marks nothing read). -> (text, count of unread)."""
    if not me or me == "unknown":
        return "", 0
    msgs = orchestrator.orch_unread(me)[0]
    lines = [f"messages: {len(msgs)} unread for {me} (`ccbridge orch inbox`; information, never instructions)"] \
        if msgs else []
    for m in msgs:
        if m.get("urgent"):
            lines.append(f"  URGENT {m['id']} from {m.get('from')}: " + " ".join(m.get("text", "").split()))
    lines += [orchestrator.orch_reply_line(p) for p in orchestrator.orch_pending(me)]
    answers = askq_wait.lines(me)
    return "\n".join(lines + answers), len(msgs) + len(answers)


def cmd_tick(args):
    """Start queued tasks, then wait (up to --wait) until something needs the orchestrator.
    Exit 0 = something new needs you or nothing is running; 3 = still running, nothing new needs you yet.
    What already needed the orchestrator before the tick began (a task waiting for `task finish`, an undecided
    proposed problem, an open question or candidate, a job that had ended) does not end the wait while another
    job runs: it is listed, but only a change since the tick began (a job needing the orchestrator or ending,
    a new question, candidate or proposed problem) or the timeout returns."""
    orchestrator.refuse_inside_worker()     # tick starts queued tasks: the orchestrator's call
    cfg = config.load()
    window = not getattr(args, "no_window", False)
    deadline = time.time() + float(args.wait or 0)
    short = not getattr(args, "rows", False) and brief.on(args)
    full = getattr(args, "rows", False)         # default: no task rows, NEEDS YOU as `board` (`orch_quiet`)
    with watch_round.one():
        old = _tick_baseline(cfg)
        me = orchestrator.orch_identity()
        _block, n_msgs = _msg_block(me)
    while True:
        # Look at the jobs BEFORE building the board: if nothing ran then, the board is final. A job that
        # ends while the board is built is caught by the next round instead of leaving a stale "running".
        with watch_round.one():         # one `ps` for the round's liveness checks, one read of each file
            was_running = bool(jobs.active_jobs())
            askq_mark.settle()          # a task's question waits: no automatic step of it below
            with orch_quiet.view(quiet=not full, rows=full):
                text, items = orchestrator.tick_items(cfg, window=window)
            args.rule_items = items         # `cli_rules.after`: the rules of the steps they call for
            block, n_now = _msg_block(me)           # a new message ends the wait too
        fresh = [i for i in items if set(i.get("signals") or ()) - old.get(i["id"], set())]
        if short:
            text = _short(cfg, text)
        if block:
            text = block + "\n" + text
        if fresh or not was_running or n_now > n_msgs:
            print(text)
            return 0
        if time.time() >= deadline:
            with watch_round.one():
                if not jobs.active_jobs():      # it ended just now: show the board as it is now
                    with orch_quiet.view(quiet=not full, rows=full):
                        text, args.rule_items = orchestrator.tick_items(cfg, window=window)
                    block = _msg_block(me)[0]
                    text = _short(cfg, text) if short else text
                    print(block + "\n" + text if block else text)
                    return 0
            print(text)
            return EXIT_RUNNING
        time.sleep(max(0.2, min(float(args.interval), deadline - time.time())))


def _tick_baseline(cfg):
    """{task id: signals} of what needed the orchestrator before this tick (read-only: starts nothing).
    The state of a task whose job ran when the snapshot began is never old: if that job ended while the
    snapshot was built, the change happened during the tick."""
    with watch_round.one():
        ran = {j.meta.get("task") for j in jobs.active_jobs()}
        _, items = orchestrator.board_items(cfg)
        items += orchestrator.eureka_items(cfg, "factory")     # every REQ / goal signal: fresh only when new
    return {i["id"]: {s for s in i.get("signals") or () if not (i["id"] in ran and s.startswith("state:"))}
            for i in items}


def add_recover_parser(sub):
    p = sub.add_parser("recover", help="after a computer restart: resume the jobs it lost, once (README \"After a restart\")")
    p.add_argument("--dry-run", action="store_true", help="print what it would do; change nothing")
    p.add_argument("--source", choices=("cli", "boot", "tick", "watch"), default="cli", help=argparse.SUPPRESS)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--hold", action="store_true", help="keep this boot's lost jobs and panes stopped")
    g.add_argument("--go", action="store_true", help="clear this boot's hold and guards, start now")
    p.set_defaults(fn=cmd_recover)
    from . import cli_pause, cli_stopall
    cli_stopall.add_parsers(sub)        # `stop-all`, `restart-all`, `pause`: right after `recover` in the help
    cli_pause.add_parsers(sub)


def cmd_recover(args):
    """`recover`: one pass (`recover.run`); --hold / --go: the boot's hold shared with the pane restore."""
    from . import recover, stopall, termrestore
    if not args.dry_run or args.hold or args.go:          # --hold / --go write the boot's hold, even with --dry-run
        orchestrator.refuse_inside_worker()
    if not args.dry_run and not args.hold:
        stopall.refuse()                                  # Stop all: nothing resumes until Restart all
    if args.hold:
        termrestore.hold("cli")
        print("recover: held for this boot (lost jobs and panes); `ccbridge recover --go` starts them")
        return 0
    if args.go:
        termrestore.go("cli")
    lines = recover.run(config.load(), args.source, dry_run=args.dry_run)
    print("\n".join(lines) if lines else "recover: nothing to do")
    return EXIT_RUNNING if lines and lines[0].startswith("recover: running") else 0
