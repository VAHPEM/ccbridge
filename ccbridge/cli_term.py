# -*- coding: utf-8 -*-
"""CLI: `term prompt` / `term argv` — the run board Terminal tab's launcher (`termlaunch`) seen from the shell.

`term prompt REPO [--pane N]` prints the orchestrator instructions generated for pane N (1-3) of REPO (read-only).
`term argv REPO PANE [--fresh]` prints, as JSON, the argv and cwd `pane_command` gives that pane and the names of the
environment variables it removes / adds (never a value). It writes the pane's session state, so it is guarded like
every orchestrator command that writes state.
`term open [--port N] [--print] [--rotate]` builds the Terminal tab's login URL (`termauth.open_url`: the board's
`#/terminal` route, the secret in the fragment), creating the secret on first use (`--rotate`: a new one, every login
and open terminal connection ends), prints it and opens it in the default browser unless `--print`. Inside a Claude
Code session (CLAUDECODE) or a run board pane (`orch_base.pane_host_ancestor`) it never prints the URL (R2 A04: a
pane's output lands in its Claude transcript / replay): it only opens the browser, and `--print` is refused. The
URL is handed to `osascript` on stdin (`open location`), never in an argv: `ps` shows every process's arguments to
every local user. Guarded (a worker must not get the secret).
`term logout` revokes every login (`termauth.revoke_all`): every cookie stops working, open terminals close."""
import json
import os
import subprocess

from . import config, orch_base, orchestrator, termauth, termlaunch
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
    hidden = in_session()
    if hidden and args.print:
        raise orchestrator.OrchestratorError("refused: `term open --print` inside a Claude Code session or a board "
                                             "pane would put the secret into its transcript; run it in your own shell")
    secret = termauth.rotate() if args.rotate else termauth.ensure_secret()
    url = termauth.open_url(port, secret)
    print("opening the Terminal tab login in the browser (URL not shown inside a Claude Code session / pane)"
          if hidden else url)
    if args.rotate:
        print("new secret: every login and open terminal ended; log in again with `ccbridge term open`")
    if not args.print:
        err = open_in_browser(url)
        if err:
            print(f"could not open the browser ({err}): " + ("run `ccbridge term open` in your own shell" if hidden
                                                             else "open the URL above yourself"))
            return 1
    return 0


def in_session():
    """True inside a Claude Code session or under a run board pane's PTY host: no secret may be printed there."""
    return bool(os.environ.get("CLAUDECODE")) or orch_base.pane_host_ancestor() is not None


def term_logout():
    orchestrator.refuse_inside_worker()
    termauth.revoke_all()
    print("every Terminal tab login revoked; open terminal connections close within seconds")
    return 0


def cmd_term(args):
    try:
        if args.op == "open":
            return term_open(args)
        if args.op == "logout":
            return term_logout()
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
