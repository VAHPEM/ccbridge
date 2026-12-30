# -*- coding: utf-8 -*-
"""What `setup.py`, `work.py` and `attacks.py` share. All of it runs as root in the machine that is thrown away; what a person does runs in that
person's account, with nothing of root's in the environment."""
import json
import os
import pwd
import shlex
import subprocess
import sys
import time
from pathlib import Path

PEOPLE = {"ve": "anna", "bo": "bert"}                   # person -> Linux account
MAIL = {"ve": "anna@example.invalid", "bo": "bert@example.invalid"}
TRIAL, RESULT, WITNESS = Path("/root/trial"), Path("/root/result.json"), Path("/var/trial")
SOCKETS = Path("/root/sockets-before.json")             # what could be connected to before anything of ccbridge's was in the machine
SRV, SLOW = Path("/srv/factory"), int(os.environ.get("SLOW") or 1)


class Fault(Exception):
    """The trial cannot go on."""


def say(text):
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def run(argv, user=None, cwd=None, limit=120, check=False, data="", env=None):
    """-> CompletedProcess; as `user` with that person's own systemd in reach."""
    argv = [str(a) for a in argv]
    if user:
        p = pwd.getpwnam(user)
        clean = {"HOME": p.pw_dir, "USER": user, "LOGNAME": user, "PATH": "/usr/local/bin:/usr/bin:/bin", "LC_ALL": "C.UTF-8", **(env or {})}
        if p.pw_uid >= 1000:
            clean["XDG_RUNTIME_DIR"] = f"/run/user/{p.pw_uid}"
        argv = ["runuser", "-u", user, "--", "env", "-i", *(f"{k}={v}" for k, v in clean.items()), *argv]
    got = subprocess.run(argv, cwd=str(cwd or "/"), input=data, capture_output=True, text=True, errors="replace", timeout=limit * SLOW)
    if got.returncode or check:
        print(f"$ {user or 'root'}: {shlex.join(argv[-8:])[:300]} -> {got.returncode}\n{(got.stdout + got.stderr)[-1500:]}", flush=True)
    if check and got.returncode:
        raise Fault(f"{user or 'root'}: {shlex.join(argv)[-200:]}: {got.returncode}: {(got.stderr or got.stdout).strip()[-400:]}")
    return got


def ccb(person, *args, **kw):
    """`ccbridge ARGS` as that person."""
    return run(["/usr/local/bin/ccbridge", *args], PEOPLE[person], **kw)


def home(person):
    return Path(pwd.getpwnam(PEOPLE[person]).pw_dir)


def wait(what, fn, limit=120, step=1.0):
    end = time.monotonic() + limit * SLOW
    while time.monotonic() < end:
        if got := fn():
            return got
        time.sleep(step)
    raise Fault(f"not within {limit * SLOW} s: {what}")


def core(code, *args):
    """A few lines of Python as the core's account, with the core's version. -> what they print, read as JSON"""
    got = run(["/usr/bin/python3", "-c", code, *args], "factory", SRV / "app" / "ccbridge", env={"HOME": str(SRV), "CCBRIDGE_HOME": str(SRV)})
    if got.returncode:
        raise Fault(f"the core was asked: {got.stderr.strip()[-400:]}")
    return json.loads(got.stdout)


def rows(sql):
    """Rows of the store, read as the core."""
    return core("import json,sys\nfrom ccbridge import store, store_door_switch\nwith store_door_switch.core_thread(), store.reader() as r:\n    print(json.dumps(r.all(sys.argv[1]), default=str))", sql)


def sockets():
    """Every Unix socket that has a file, and every one without that listens (`@name`)."""
    with open("/proc/net/unix", encoding="utf-8") as fh:
        rows_ = [ln.split() for ln in fh]
    found = {r[-1] for r in rows_ if r[-1].startswith("@") and r[3] == "00010000"}
    return found | set(run(["find", "/", "-path", "/proc", "-prune", "-o", "-type", "s", "-print"]).stdout.splitlines())


def result(**more):
    d = json.loads(RESULT.read_text()) if RESULT.exists() else {}
    d.update(more)
    RESULT.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    return d


def main(fn):
    try:
        sys.exit(fn(sys.argv[1:]))
    except (Fault, subprocess.SubprocessError, OSError, ValueError, KeyError) as e:
        say(f"FAULT {type(e).__name__}: {e}")
        result(fault=f"{type(e).__name__}: {e}"[:1000])
        sys.exit(1)
