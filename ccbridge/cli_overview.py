# -*- coding: utf-8 -*-
"""`ccbridge overview [--json] [--hours H | --new]` (read-only: cards, then events, one line each; `--new`: only the
events the watch's last line covered) and `ccbridge overview
watch` (for Monitor; docs/overview.md "Contract: feed"). The watch writes its cursor, so it is the orchestrator's:
`refuse_inside_worker` first, like `ccbridge watch`; the read-only listing is not (it shows what runs.json shows)."""
import json
import time

from . import config, orchestrator, overview_feed, overview_pane, overview_watch, watch_round
from .orch_owner import age


def card_line(c):
    st = c["steps"]
    cur = f"; now {c['current']['id']}" if c.get("current") else ""
    wait = f"; waiting: {c['waiting']}" if c.get("waiting") else ""
    nxt = f"; next: \"{c['next']}\"" if c.get("next") else ""
    return (f"{c['repo']} {c['short']} \"{c['title']}\" ({st['done']}/{st['total']} steps{cur}; owner "
            f"{c['owner'] or 'unknown'}{wait}{nxt})")


def event_line(e, now):
    return f"{age(max(0.0, now - e['ts']))} ago {'!' if e['severity'] == 'severe' else '-'} {e['kind']}: {e['text']}"


def cmd_overview(args):
    if getattr(args, "overview_cmd", None) == "watch":       # argparse sets fn of the subcommand; kept for safety
        return cmd_overview_watch(args)
    now = time.time()
    if getattr(args, "new", False):
        return overview_new(args, now)
    hours = getattr(args, "hours", None)
    if hours is not None:
        if not 0 < hours <= 24 * 30:
            from .cli_base import UsageError
            raise UsageError("--hours must be above 0, at most 720")
        cfg = dict(config.load())
        cfg["overview_event_hours"] = max(1, int(-(-hours // 1)))       # whole hours, rounded up
        doc = overview_feed.build(now=now, cfg=cfg)
        doc["events"] = [e for e in doc["events"] if e["ts"] >= now - hours * 3600]
    else:
        doc = overview_feed.build()
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=1))
        return 0
    act = [c for c in doc["cards"] if c.get("active", True)]
    paused = [c for c in doc["cards"] if not c.get("active", True)]
    print(f"{doc['running']} running plan(s)" + (":" if act else ""))
    for c in act:
        print("  " + card_line(c))
    if paused:
        print(f"{len(paused)} paused (nobody works on them):")
        for c in paused:
            print("  " + card_line(c) + (f" - {c['idle_reason']}" if c.get("idle_reason") else ""))
    print(f"{len(doc['events'])} notable event(s)" + (", newest first:" if doc["events"] else ""))
    for e in doc["events"]:
        print("  " + event_line(e, now))
    return 0


def overview_new(args, now):
    """`ccbridge overview --new`: exactly the events the watch's last line covered (needs Ve, incidents, completed
    stages; most urgent first), from its cursor (read-only). No line yet: says so."""
    evs = overview_watch.covered()
    if args.json:
        print(json.dumps({"schema": overview_feed.SCHEMA, "events": evs or []}, ensure_ascii=False, indent=1))
        return 0
    if evs is None:
        print("no wake yet: the watch has printed no line")
        return 0
    print(f"{len(evs)} event(s) of the last wake, most urgent first:")
    for e in evs:
        print("  " + event_line(e, now))
    return 0


def cmd_overview_watch(args):
    orchestrator.refuse_inside_worker()     # it writes the watch cursor: the orchestrator's call
    try:
        fh = overview_watch.lock()
    except overview_watch.AlreadyRuns as e:
        print(f"overview watch already runs (pid {e})")
        return 2
    try:
        return overview_watch.watch(config.load(), interval=max(0.5, float(args.interval)), rounds=args.rounds,
                                   once=bool(getattr(args, "once", False)), starter=watch_round.Starter())
    except KeyboardInterrupt:
        return 0
    finally:
        fh.close()


def cmd_overview_restart(args):
    """The Overview tab's Restart from the CLI: a NEW conversation (overview_pane.server_restart). Exit 2 + the text
    when it is not open, Stop all holds, or one restart runs already."""
    orchestrator.refuse_inside_worker()     # it stops and starts a pane: the orchestrator's call
    try:
        state = overview_pane.server_restart("cli")
    except overview_pane.PaneError as e:
        print(str(e))
        return 2
    print(f"Overview pane restarted in a new conversation: {state}")
    return 0
