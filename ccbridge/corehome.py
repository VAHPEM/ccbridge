# -*- coding: utf-8 -*-
"""The core in an account of its own (docs/design/STORE.md 5.1): who this process is, and which account must hold each socket.

Config `core` names the core's account; "" (the default): everything runs in one account, and all of this module says so. The switch is per ccbridge
home, so another home of the same machine (a test's) never meets the core. With it on:

    <core_run>/board.sock, door.sock      the core's: 0660, group `people`; `core_run` is /run/factory
    <core_run>-people/ACCOUNT/term.sock   that person's: the folder is ACCOUNT's with the core's group (2710), made by root at boot, so no other
                                          person can reach the socket or take its place

A name in the config proves nothing: whoever connects compares the user id that the kernel says with `owner`. An account that does not exist has the id
`NOBODY`, which no process has. Standard library only."""
import functools
import json
import os
import pwd
import re
from pathlib import Path

from . import config

NOBODY = -1
RUN = "/run/factory"
ACCOUNT = re.compile(r"[a-z_][a-z0-9_-]{0,31}\Z")
SHARED = ("board", "door")                 # the core's sockets, for every person
_merger = {"pid": None}                   # `merger`
_seen = {"sig": None, "said": ("", RUN)}


def check_config(cfg):
    """SystemExit for a `core` or `core_run` that can be none."""
    if not isinstance(cfg["core"], str) or cfg["core"] and not ACCOUNT.match(cfg["core"]):
        raise SystemExit('ccbridge: core must be the name of the core\'s Linux account, or "" when there is one account')
    if not isinstance(cfg["core_run"], str) or not os.path.isabs(cfg["core_run"]):
        raise SystemExit("ccbridge: core_run must be the absolute path of the core's folder of sockets")
    if cfg["core"] and (cfg["store"], cfg["door"]) != ("on", "on"):
        raise SystemExit("ccbridge: core needs store=on and door=on: the door is a person's only way to the core")


def _said():
    """(core, core_run) of this home's config.json, read again when the file changed. Another key that is wrong in it changes nothing here; a file
    that cannot be read keeps the last answer: never the one account after the core's."""
    p = config.path()
    try:
        st = os.stat(p)
        sig = (str(p), st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = (str(p),)
    if _seen["sig"] != sig:
        said = ("", RUN)
        try:
            with open(p, encoding="utf-8") as fh:
                d = json.load(fh)
            core, run = d.get("core", ""), d.get("core_run", RUN)
            if isinstance(core, str) and ACCOUNT.match(core) and isinstance(run, str) and os.path.isabs(run):
                said = (core, run)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError):
            if _seen["sig"] and _seen["sig"][0] == str(p):
                return _seen["said"]
        _seen.update(sig=sig, said=said)
    return _seen["said"]


def account():
    """The core's account, or "" when everything runs in one."""
    return _said()[0]


def uid_of(name):
    try:
        return pwd.getpwnam(name).pw_uid
    except (KeyError, ValueError):
        return NOBODY


def is_core():
    """This process is the core's."""
    return bool(account()) and uid_of(account()) == os.getuid()


def merger(main):
    """Around the `main` of a merge queue's process: as the core's it is nobody's and reads the tasks of all (`store_people.viewer`). No other process
    of the core does: a page that did not say for whom it is made gets an error, never somebody's private names."""
    @functools.wraps(main)
    def run(*args, **kw):
        was, _merger["pid"] = _merger["pid"], os.getpid()
        try:
            return main(*args, **kw)
        finally:
            _merger["pid"] = was
    return run


def merges():
    return _merger["pid"] == os.getpid() and is_core()


def is_person():
    """This process is a person's, and the core has another account."""
    return bool(account()) and not is_core()


def program(path):
    """Is `path` a version of ccbridge that core and people run (`app/ccbridge-<commit>`)? It is no clone that anybody works in."""
    root = config.repo_root()
    return bool(account()) and root.name.startswith("ccbridge-") and os.path.dirname(os.path.realpath(path)) == str(root.parent) \
        and os.path.basename(os.path.realpath(path)).startswith("ccbridge-")


def told(what):
    """`what`, a folder or a record with its "repo", before the core hears of it. The core cannot look into this home, so it could not see that the
    folder is a clone of a repository that it knows: this process, which can, has the store write that down first."""
    path = what.get("repo") if isinstance(what, dict) else what
    if path and is_person() and not program(path):
        from . import repoid
        repoid.meet(path)
    return what


def for_suites():
    """The core's folders that its merge suites need and the box else hides, each whole: its programs, the queue's working trees and the bare copies
    (which every person may read). [] in a person's process: there `app` is another thing, and /srv is not theirs."""
    home = os.path.realpath(config.home())
    return [os.path.join(home, x) for x in ("app", "mergeq", "repos")] if is_core() else []


def write_open(path, doc, mode=0o644):
    """`jobs.write_json` for a file that another account reads: the mode is set before the file has its name, so nobody meets it unreadable."""
    from . import jobs, store_freeze
    path = Path(path)
    tmp = path.with_name(f"{path.name}.open{os.getpid()}")
    with store_freeze.write(path):
        jobs.write_json(tmp, doc)
        os.chmod(tmp, mode)
        os.replace(tmp, path)


def run():
    return Path(_said()[1])


def people_run():
    return Path(_said()[1] + "-people")


def terminal(name):
    """The socket of the terminal server of the Linux account `name`."""
    if not ACCOUNT.match(name or ""):
        raise ValueError(f"not an account: {name!r}")
    return people_run() / name / "term.sock"


def socket(name):
    """The path of this home's server `name` when the core has its own account, else None: `boardsock` has it in the home then."""
    if not account():
        return None
    if name in SHARED:
        return run() / f"{name}.sock"
    if name == "term" and is_person():
        return terminal(pwd.getpwuid(os.getuid()).pw_name)
    return None


def owner(name):
    """The user id that must be at the other end of the server `name` (a name, or a terminal server's `Path`)."""
    if not account():
        return os.getuid()
    if isinstance(name, Path):
        return uid_of(name.parent.name) if name.parent.parent == people_run() else os.getuid()
    return uid_of(account()) if name in SHARED else os.getuid()


def open_up(p, mode):
    """`p` (a socket or a record) to the group of its folder: the core's people, or the core. OSError when we are not in that group."""
    if os.stat(p).st_gid != (gid := os.stat(p.parent).st_gid):
        os.chown(p, -1, gid)
    os.chmod(p, mode)
