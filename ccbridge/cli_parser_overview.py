# -*- coding: utf-8 -*-
"""The argparse parsers of `overview` and `overview watch` (docs/overview.md "Contract: feed");
`cli_parser.build_parser` calls `add_overview_parsers`."""
import argparse

from .cli_overview import cmd_overview, cmd_overview_restart, cmd_overview_watch


def add_overview_parsers(sub):
    p = sub.add_parser("overview", help="every running plan (cards) and the notable events of all repos, read-only")
    p.add_argument("--json", action="store_true", help="the feed as JSON (= /api/overview.json)")
    p.add_argument("--hours", type=float, default=None, metavar="H",
                   help="events of the last H hours (default: config overview_event_hours)")
    p.add_argument("--new", action="store_true",
                   help="only the events the watch's last line covered (needs Ve, incidents, completed stages): "
                   "the one read per wake")
    p.set_defaults(fn=cmd_overview)
    osub = p.add_subparsers(dest="overview_cmd")
    w = osub.add_parser("watch", help="one line when something needs Ve or went wrong (at once) or stages completed "
                        "(at most once per overview_batch_min), silent otherwise; one per Mac; --once: exit after "
                        "that line")
    w.add_argument("--once", action="store_true",
                   help="exit 0 right after the first line (the cursor marks it seen, so a new --once never "
                   "repeats it); for the Bash tool's run_in_background: the exit is the wake")
    w.add_argument("--interval", type=float, default=30, metavar="SECONDS")
    w.add_argument("--rounds", type=int, default=None, help=argparse.SUPPRESS)
    w.set_defaults(fn=cmd_overview_watch)
    r = osub.add_parser("restart", help="restart the open Overview pane in a NEW conversation (the page's Restart)")
    r.set_defaults(fn=cmd_overview_restart)
