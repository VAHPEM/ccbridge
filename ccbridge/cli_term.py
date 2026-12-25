# -*- coding: utf-8 -*-
"""CLI: `term prompt` / `term argv` — the run board Terminal tab's launcher (`termlaunch`) seen from the shell.

`term prompt REPO [--pane N]` prints the orchestrator instructions generated for pane N (1-3) of REPO (read-only).
`term argv REPO PANE [--fresh]` prints, as JSON, the argv and cwd `pane_command` gives that pane and the names of the
environment variables it removes / adds (never a value). It writes the pane's session state, so it is guarded like
every orchestrator command that writes state.
`term open [--port N] [--print] [--rotate]` builds the Terminal tab's login URL (`termauth.open_url`: the board's
`#/terminal` route, the secret in the fragment), creating the secret on first use (`--rotate`: a new one, every login
and open terminal connection ends), prints it and opens it in the default browser unless `--print`. Inside a Claude
Code session (CLAUDECODE) or a run board pane (`in_session`; also when it cannot tell) it never prints the URL (R2 A04:
a pane's output lands in its Claude transcript / replay): it only opens the browser, and `--print` is refused. The
URL is handed to `osascript` on stdin (`open location`), never in an argv: `ps` shows every process's arguments to
every local user. Linux: `xdg-open` gets the path of a page only Ve can read that leads to the URL (`_open_linux`).
Guarded (a worker must not get the secret).
`term logout` revokes every login (`termauth.revoke_all`): every cookie stops working, open terminals close.
`term restore --dry-run | --status | --hold | --go`: the panes that come back after a Mac restart (`termrestore`).
"""
import contextlib
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from . import boardproof, config, orch_base, orchestrator, proctree, termauth, termlaunch, watch_round
from .cli_base import UsageError


PAGE_S = 15.0            # s the redirect page stays: a browser that starts cold on a slow machine must still read it
PAGE_DIR, STALE_S = "open", 120.0      # <home>/term/open; a page older than this was left by a killed command
WIRING = ("CCBRIDGE_", "BEACON_", "CLAUDE", "ANTHROPIC_", "AI_AGENT")    # `browser_env` drops names that begin so

_sleep = time.sleep      # tests swap it


def browser_env(env=None):
    """Linux: the environment for a program of the user's own that outlives this command (the browser). Without the kill
    tags (closing the pane, Stop all or a pause would end it) and whatever ccbridge, beacon or Claude Code put there;
    everything else stays (DISPLAY, WAYLAND_DISPLAY, XAUTHORITY, DBUS_SESSION_BUS_ADDRESS, XDG_*, ...)."""
    out = {k: v for k, v in (os.environ if env is None else env).items() if not k.startswith(WIRING)}
    paths = termlaunch._pythonpath(out.pop("PYTHONPATH", ""))         # `bin/ccbridge` put its own folder there
    return dict(out, PYTHONPATH=paths) if paths else out


def _open_linux(url, hidden=False):
    """url -> the default browser via `xdg-open` -> None or the error text. /proc/<pid>/cmdline shows every argv to
    every local user, so the argv is only the path of a page (0600, in a 0700 folder of `term/`, which workers may not
    read) that leads to the url. A loopback server would not do: its address is in the argv, so any user could ask it
    first. This command waits for the browser to read the page, then removes it; it says so first, and what to do when
    the browser cannot read it (a snap browser sees no hidden folder of the home folder, and xdg-open still exits 0)."""
    opener = shutil.which("xdg-open")
    if not opener:
        return "no xdg-open"
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "no display"
    page = None
    try:
        d = termauth.term_dir() / PAGE_DIR
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        for old in d.glob("*.html"):
            with contextlib.suppress(OSError):
                if time.time() - old.stat().st_mtime > STALE_S:
                    old.unlink()
        fd, page = tempfile.mkstemp(suffix=".html", dir=d)               # mkstemp: 0600, a new file
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write('<!doctype html><meta charset="utf-8"><meta name="color-scheme" content="dark">'
                     '<meta name="referrer" content="no-referrer">'
                     f'<meta http-equiv="refresh" content="0;url={html.escape(url)}"><title>ccbridge</title>\n')
        end = time.monotonic() + PAGE_S
        p = subprocess.Popen([opener, page], env=browser_env(), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        print(f"waiting up to {PAGE_S:.0f} s for the browser to read the login page; if it shows \"file not found\", "
              + ("run `ccbridge term open` in your own shell" if hidden else "open the URL above yourself"), flush=True)
        with contextlib.suppress(subprocess.TimeoutExpired):             # still running: xdg-open became the browser
            if p.wait(timeout=PAGE_S):
                return f"xdg-open exit {p.returncode}"
        _sleep(max(0.0, end - time.monotonic()))
    except (OSError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"
    finally:
        if page:
            with contextlib.suppress(OSError):
                os.unlink(page)
    return None


def open_in_browser(url, hidden=False):
    """url -> the default browser (macOS `open location`, the script on stdin) -> None or the error text. `hidden`: the
    URL was not shown."""
    if proctree._linux():
        return _open_linux(url, hidden)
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
                                             "pane would put the secret into its transcript; run it in your own shell "
                                             "(there already? `ps` could not tell who asks: run it again)")
    try:
        host = boardproof.host(port, v6=True)
    except boardproof.NotOwn as e:           # before `--rotate` too: a refusal changes nothing
        print(e, file=sys.stderr)
        return 1
    secret = termauth.rotate() if args.rotate else termauth.ensure_secret()
    url = termauth.open_url(port, secret, host)
    print("opening the Terminal tab login in the browser (URL not shown inside a Claude Code session / pane, or when "
          "`ps` cannot tell)"
          if hidden else url)
    if args.rotate:
        print("new secret: every login and open terminal ended; log in again with `ccbridge term open`")
    if not args.print:
        err = open_in_browser(url, hidden)
        if err:
            print(f"could not open the browser ({err}): " + ("run `ccbridge term open` in your own shell" if hidden
                                                             else "open the URL above yourself"))
            return 1
    return 0


def in_session():
    """True inside a Claude Code session or under a run board pane's PTY host, or when a failed look (`ps`) leaves open
    whether one is above (`orch_base.perhaps_above`): no secret may be printed there."""
    if os.environ.get("CLAUDECODE"):
        return True
    with watch_round.one():                  # one look for both questions
        return orch_base.pane_host_ancestor() is not None or bool(orch_base.perhaps_above(lambda d: True))


def term_logout():
    orchestrator.refuse_inside_worker()
    termauth.revoke_all()
    print("every Terminal tab login revoked; open terminal connections close within seconds")
    return 0


def restore_dry_run():
    """-> one line per recorded pane not running: what a restore would do now, and why. Writes nothing."""
    from . import termctx, termrecord, termrestore as tr, termsess
    bi = tr._bi()
    bt = bi.boot_ts()
    p = tr._mine(bi.read(), bt) or {}
    done = {(q.get("key"), q.get("pane")): q for q in p.get("queue", [])}
    lines = [f"boot {tr._iso(bt) if bt else 'unknown (could not be read)'}; "
             f"{'this boot was seen at ' + tr._iso(p['first_seen']) if p.get('first_seen') else 'not seen yet'}"]
    for e in sorted(termrecord.read_record().values(), key=lambda e: (e["repo"], e["pane"])):
        state, why = tr.classify(e, bt)
        if state == "skipped" and why == "already running":
            continue                         # a running pane is no news (it showed as pending: Ve, 11 Dec 2026)
        if state == "pending":
            kind = termsess.kind(e["pane"])
            if kind == "claude":
                tok = termctx.usage(e["repo"], e["pane"]).get("context_tokens")
                limit = int(config.load().get("pane_resume_max_tokens", 150000))
                how = f"summary ({tok} tokens)" if isinstance(tok, int) and tok >= limit else "resume"
            else:
                how = "Eureka open" if kind == "eureka" else "fresh shell"
            what = f"restore ({how})"
        else:
            what = f"skip: {why}" if state else f"wait: {why}"
        seen = done.get((e["key"], e["pane"]))
        lines.append(f"{e['repo']} pane {e['pane']}: {what}"
                     + (f" [this boot: {seen.get('state')}{' - ' + seen['why'] if seen.get('why') else ''}]"
                        if seen else ""))
    return lines


def term_restore(how):
    """`term restore --dry-run | --status | --hold | --go` (termrestore). --hold / --go write: orchestrator only."""
    from . import termrestore
    try:
        termrestore._bi()
    except ImportError as e:                 # bootinfo (task t1210-112823) not merged yet
        print(f"term restore: ccbridge.bootinfo unavailable ({e})", file=sys.stderr)
        return 1
    if how == "dry-run":
        from . import bootinfo
        with bootinfo.writes_nothing():
            print("\n".join(restore_dry_run()))
        return 0
    if how in ("hold", "go"):
        orchestrator.refuse_inside_worker()
    st = termrestore.hold("cli") if how == "hold" else termrestore.go("cli") if how == "go" else termrestore.status()
    print(json.dumps(st, indent=1, ensure_ascii=False))
    return 0


def cmd_term(args):
    try:
        if args.op == "restore":
            return term_restore(args.how)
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
