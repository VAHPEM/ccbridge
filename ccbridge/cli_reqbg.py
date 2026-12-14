# -*- coding: utf-8 -*-
"""`req bg start|list|pause|resume|stop` (`orch_reqbg`; docs/ARCHITECTURE.md "REQ background runs"). Who may run
which: `eureka_role.gate` first (an Eureka: its own REQ's runs), then `orch_reqbg`'s gates."""
import json

from . import orchestrator
from .cli_base import UsageError

OPTS = ("--name", "--cwd")


def split(args):
    """`req bg start REQ-N --name NAME [--cwd DIR] -- ARGV...`: argparse's REMAINDER takes all after REQ-N, so the
    leading `--name` / `--cwd` (also `--opt=value`) are read here, up to `--`. -> (name, cwd, argv)."""
    got, rest = {"--name": args.name, "--cwd": args.cwd}, list(args.argv or [])
    while rest and rest[0] != "--":
        opt, eq, val = rest[0].partition("=")
        if opt not in OPTS:
            break
        if not eq:
            if len(rest) < 2:
                raise UsageError(f"{opt} needs a value")
            val, rest = rest[1], rest[1:]
        got[opt], rest = val, rest[1:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    if not got["--name"]:
        raise UsageError("--name is required: `req bg start REQ-N --name NAME [--cwd DIR] -- ARGV...`")
    if not rest:
        raise UsageError("no command after `--`: `req bg start REQ-N --name NAME [--cwd DIR] -- ARGV...`")
    return got["--name"], got["--cwd"], rest


def cmd_req_bg_start(args):
    orchestrator.refuse_inside_worker()
    name, cwd, argv = split(args)
    rec = orchestrator.req_bg_start(args.req, name, argv, cwd=cwd)
    print(f"{args.req} run {rec['name']} running (pid {rec['pid']})")
    print(f"stdout: {rec['out']}")
    print(f"stderr: {rec['err']}")


def cmd_req_bg_list(args):
    rows = orchestrator.req_bg_list(args.req)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    if not rows:
        print("no background runs")
    for x in rows:
        print(f"{x['req']} {x['name']}: {x['state']} pid {x['pid']} since {x['since']}\n  out: {x['out']}\n"
              f"  err: {x['err']}")


def cmd_req_bg_control(args):
    orchestrator.refuse_inside_worker()
    for name, what in orchestrator.req_bg_control(args.req, args.bg_cmd, args.name, why=args.why,
                                                  ve_words=args.ve_words or ""):
        print(f"{args.req} run {name}: {what}")
