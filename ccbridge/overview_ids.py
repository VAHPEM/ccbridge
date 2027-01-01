# -*- coding: utf-8 -*-
"""Who the Overview pane is (docs: Overview tab design, "Contract: pane"). One Claude Code pane per machine: the string
pane id `"ov"` (`eureka_ids.OVERVIEW`, kind "overview") of a fixed pseudo-repo, the plain folder
`<CCBRIDGE_HOME>/overview/home/` (never git, made 0700 by `home(create=True)`), key `key()` = `webterm.repo_key` of
that folder. Its pane dir `pane_dir()` = `termsess.pane_path(key(), "ov")`: one per machine by construction.

Role by process ancestry only, never env (`CCBRIDGE_TERM_PANE`, `CCBRIDGE_ORCH` are labels): `caller()` is true when
the live PTY host above this process (`orch_base.pane_host_ancestor`: pid + start time checked against the pane's
state.json, a foreign kill tag refused) is the host of the Overview pane dir, by the dir's NAME (the hash of key and
pid, which no process of a pane can choose). Any doubt (no host, two hosts with that tag, `ps` failed, an error)
-> False. Standard library only."""
import os

from . import config, eureka_ids

PID = eureka_ids.OVERVIEW


def home(create=False):
    """The Overview pane's working folder; `create`: made (0700) when missing."""
    d = config.home() / "overview" / "home"
    if create:
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    return d


def key():
    """The pseudo-repo key of `home()` (as every Terminal repo's: `webterm.repo_key` of its real path)."""
    from . import webterm
    return webterm.repo_key(str(home()))


def pane_dir():
    """The Overview pane's directory (not created)."""
    from . import termsess
    return termsess.pane_path(key(), PID)


def is_overview_dir(d):
    """Is `d` (a path) the Overview pane's dir? By its name only (the hash of key and pid)."""
    try:
        return bool(d) and os.path.basename(os.path.normpath(str(d))) == pane_dir().name
    except Exception:  # noqa: BLE001 - a refused home or the like: no
        return False


def caller(snapshot=None):
    """True only when this process runs under the live PTY host of the Overview pane (see the module docstring)."""
    from . import orch_base
    try:
        hosts = orch_base._known_pane_hosts()
        if not hosts:
            return False
        tag = orch_base.pane_host_ancestor(snapshot)
        if not tag:
            return False
        dirs = [d for d, t, _start in hosts.values() if t == tag]
        return len(dirs) == 1 and is_overview_dir(dirs[0])
    except Exception:  # noqa: BLE001 - any doubt: not the Overview pane
        return False
