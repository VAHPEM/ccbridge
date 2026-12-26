# -*- coding: utf-8 -*-
"""The sandbox of a REQ background run on a Mac: `sandbox-exec` with a profile (SBPL). `reqbg_proc` uses it."""
import os
import subprocess

from .. import reqbg_proc

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Round 6: ARGV runs confined (the wrapper stays outside and writes the record) under an ALLOW-list for writes: only
# the ccbridge home's scratch/ (minus scratch/orchestrator/; the run's out dir is in it) and logs/, the temp dirs, the
# user's ~/Library/Caches and ~/.cache, and /dev/null, /dev/tty*, /dev/fd. Nothing else: no repo, no dotfile, no Python
# user site (P12). No way out of the sandbox: exec of launchctl / open / osascript / crontab / at / automator denied
# (by path and signing identifier: a copy is refused too), AppleEvents and the LaunchServices services denied (P11).
# No read of a home's term/ (Terminal login secret, cookies, pane sockets: P13) or ~/.ssh. The sandbox is inherited
# and cannot be left, so a fully detached descendant is still refused (`confined`). Paths as given and resolved (the
# sandbox matches resolved ones); the user's home both by HOME and by the password database. SBPL: the last match
# wins, so the order below is the precedence (a home or HOME inside a temp dir is still denied).
# Linux: the same limits by bubblewrap, `reqbg_bwrap`; `reqbg_proc` chooses.
NO_EXEC = ("/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript", "/usr/bin/osacompile", "/usr/bin/crontab",
           "/usr/bin/at", "/usr/bin/batch", "/usr/bin/automator")
NO_EXEC_IDS = ("com.apple.xpc.launchctl", "com.apple.open", "com.apple.osascript", "com.apple.osacompile",
               "com.apple.crontab", "com.apple.at", "com.apple.batch", "com.apple.automatorCLI")
LAUNCHCTL_ID = NO_EXEC_IDS[0]
TEMP_DIRS = ("/private/tmp", "/private/var/folders", "/tmp", "/var/folders")
UNIX_OK = ("/private/var/run/mDNSResponder", "/private/var/run/syslog")  # the only unix sockets a run may connect to


def _q(s):
    if any(c in s for c in '"\\\n\r\0'):
        raise RuntimeError(f"a path the sandbox profile cannot hold: {s!r}")
    return f'"{s}"'


def _sub(*paths):
    return " ".join(f"(subpath {_q(x)})" for p in paths for x in reqbg_proc._both(p))


def profile(home=None):
    """The run's sandbox profile (SBPL) for `home` (default: this home)."""
    hs, us = reqbg_proc.homes(home), reqbg_proc._users()
    temp = list(TEMP_DIRS) + ([os.environ["TMPDIR"]] if os.path.isabs(os.environ.get("TMPDIR", "")) else [])
    j = os.path.join
    rules = ["(version 1)(allow default)", "(deny file-write*)",
             f"(allow file-write* {_sub(*temp)} (literal \"/dev/null\") (regex #\"^/dev/tty\") (subpath \"/dev/fd\"))",
             f"(deny file-write* {_sub(*us)})",
             f"(allow file-write* {_sub(*[j(u, 'Library', 'Caches') for u in us] + [j(u, '.cache') for u in us])})",
             f"(deny file-write* file-read* {_sub(*[j(h, 'term') for h in hs] + [j(u, '.ssh') for u in us])})",
             f"(deny file-write* {_sub(*hs)})",
             f"(allow file-write* {_sub(*[j(h, d) for h in hs for d in ('scratch', 'logs')])})",
             f"(deny file-write* {_sub(*[j(h, 'scratch', 'orchestrator') for h in hs])})",
             "(deny file-read* file-write* " + " ".join(f"(literal {_q(j(h, reqbg_proc.GATE))})" for h in hs) + ")",
             "(deny process-exec " + " ".join(f"(literal {_q(x)})" for x in NO_EXEC)
             + " " + " ".join(f'(signing-identifier "{i}")' for i in NO_EXEC_IDS) + ")",
             "(deny appleevent-send)",
             # P14: connect() to a unix socket is network-outbound, not file-read: pane hosts, Claude Code, MCP
             # servers and other agents listen on them. Only DNS and syslog; TCP / UDP stay open.
             "(deny network-outbound (remote unix-socket))",
             "(allow network-outbound " + " ".join(f"(remote unix-socket (path-literal {_q(s)}))" for s in UNIX_OK)
             + ")",
             '(deny mach-lookup (global-name-regex #"^com\\.apple\\.coreservices\\.") '
             '(global-name-regex #"^com\\.apple\\.lsd\\."))']
    return "\n".join(rules)


def sandboxed(run, home=None):
    """`run` prefixed with `sandbox-exec` and the run's profile for `home` (default: this home)."""
    return [SANDBOX_EXEC, "-p", profile(home), "--"] + list(run)


def preflight(home=None):
    """Raise RuntimeError unless `sandbox-exec` is there and takes the profile (P6: a run never starts unconfined)."""
    if not os.access(SANDBOX_EXEC, os.X_OK):
        raise RuntimeError(f"no {SANDBOX_EXEC}: a REQ background run runs only in its sandbox")
    try:
        p = subprocess.run(sandboxed(["/usr/bin/true"], home), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"the run's sandbox could not be tried: {type(e).__name__}: {e}") from None
    if p.returncode != 0:
        msg = p.stderr.decode("utf-8", "replace").strip().splitlines()[:1]
        raise RuntimeError(f"the run's sandbox does not work here (exit {p.returncode}: {msg[0] if msg else '?'})")
