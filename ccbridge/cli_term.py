# -*- coding: utf-8 -*-
"""CLI: `term prompt` / `term argv` — the run board Terminal tab's launcher (`termlaunch`) seen from the shell.

`term prompt REPO [--pane N]` prints the orchestrator instructions generated for pane N (1-3) of REPO (read-only).
`term argv REPO PANE [--fresh]` prints, as JSON, the argv and cwd `pane_command` gives that pane and the names of the
environment variables it removes / adds (never a value: the env holds the pane token). It writes the pane's session
state (and the pane token on first use), so it is guarded like every orchestrator command that writes state.
`term open [--port N] [--print] [--rotate]` builds the Terminal tab's login URL (`termauth.open_url`: the board's
`#/terminal` route, the secret in the fragment), creating the secret on first use (`--rotate`: a new one, every old
cookie stops working), prints it and opens it in the default browser unless `--print`. The URL is handed to
`osascript` on stdin (`open location`), never in an argv: `ps` shows every process's arguments to every local user.
Guarded (a worker must not get the secret)."""
import json
import subprocess

from . import config, orchestrator, termauth, termlaunch
from .cli_base import UsageError


def open_in_browser(url):
    """url -> the default browser (macOS `open location`, the script on stdin) -> None or the error text."""
    script = 'open location "%s"\n' % url.replace("\\", "").replace('"', "")
    try:
        p = subprocess.run(["osascript", "-"], input=script, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"
    return None if p.returncode == 0 else (p.stderr.strip() or f"osascript exit {p.returncode}")[:300]


def term_open(args):
    orchestrator.refuse_inside_worker()
    port = args.port if args.port is not None else int(config.load()["graph_port"])
    if not 0 < port < 65536:
        raise UsageError(f"bad port {port}")
    secret = termauth.rotate() if args.rotate else termauth.ensure_secret()
    url = termauth.open_url(port, secret)
    print(url)
    if args.rotate:
        print("new secret: every browser logged in before must open this URL again")
    if not args.print:
        err = open_in_browser(url)
        if err:
            print(f"could not open the browser ({err}): open the URL above yourself")
            return 1
    return 0


def cmd_term(args):
    try:
        if args.op == "open":
            return term_open(args)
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
