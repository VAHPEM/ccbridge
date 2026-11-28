# -*- coding: utf-8 -*-
"""CLI: `term prompt` / `term argv` — the run board Terminal tab's launcher (`termlaunch`) seen from the shell.

`term prompt REPO [--pane N]` prints the orchestrator instructions generated for pane N (1-3) of REPO (read-only).
`term argv REPO PANE [--fresh]` prints, as JSON, the argv and cwd `pane_command` gives that pane and the names of the
environment variables it removes / adds (never a value: the env holds the pane token). It writes the pane's session
state (and the pane token on first use), so it is guarded like every orchestrator command that writes state."""
import json

from . import orchestrator, termlaunch
from .cli_base import UsageError


def cmd_term(args):
    try:
        if args.op == "prompt":
            print(termlaunch.build_prompt(args.repo, args.pane), end="")
            return 0
        orchestrator.refuse_inside_worker()
        d = termlaunch.describe(args.repo, args.pane, fresh=args.fresh)
    except ValueError as e:
        raise UsageError(str(e))
    c = d["command"]
    print(json.dumps({"argv": c["argv"], "cwd": c["cwd"], "env_removed": d["removed"], "env_added": d["added"]},
                     indent=1, ensure_ascii=False))
    return 0
