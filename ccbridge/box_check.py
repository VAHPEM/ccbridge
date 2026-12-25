# -*- coding: utf-8 -*-
"""Does the box (`box.py`) hold on this machine? A tiny run in it (`probe`), `doctor`'s rows, and `hidden`: the places no box shows,
for the Mast plugin's own list (its sandbox inside the box hides them a second time)."""
import os
import subprocess

from . import box, config

_LOOK = """import os, sys
bad = [p for p in sys.argv[1:] if os.path.lexists(p)]
print("shows " + ", ".join(bad) if bad else "ok")"""


def probe(cfg=None):
    """A tiny run in a box. -> None when it holds, else why not."""
    gone = [os.path.join(h, "store") for h in box.homes()] + [os.path.join(u, ".ssh") for u in box.users()] + \
        ["/run/docker.sock", "/run/libvirt", "/run/user"]
    try:
        p = box.popen(box.Box(cfg or config.load(), tool_paths=[]), [box.PYTHON, "-I", "-S", "-c", _LOOK] + gone, "/",
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except box.BoxError as e:
        return str(e)
    try:
        said = p.communicate(timeout=box.START_S)[0].decode("utf-8", "replace").strip()
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        return f"a tiny run in it did not end in {box.START_S:g} s"
    return None if said == "ok" else said or f"exit {p.returncode}"


def hidden():
    """The places a worker's box hides, as absolute paths (a socket only when it is there)."""
    out = ["/srv", "/backup"] + [p for p in (*box.HOLDS.values(), f"/run/user/{os.getuid()}") if os.path.exists(p)]
    out += [os.path.join(u, x) for u in box.users() for x in box.SECRET_HOME if x not in (".claude", ".claude.json")]
    out += [os.path.join(h, x) for h in box.homes() for x in ("store", "spool")]
    return list(dict.fromkeys(out))


def listeners():
    """The TCP ports something listens on at 127.0.0.1 / ::1 only: in reach of every box, so each needs a login of its own."""
    out = set()
    for f, local in (("tcp", ("0100007F",)), ("tcp6", ("00000000000000000000000001000000", "0000000000000000FFFF00000100007F"))):
        try:
            with open("/proc/net/" + f, encoding="ascii") as fh:
                rows = [ln.split() for ln in fh.readlines()[1:]]
        except OSError:
            continue
        out |= {int(r[1].split(":")[1], 16) for r in rows if r[3] == "0A" and r[1].split(":")[0] in local}
    return sorted(out)


def own_door():
    """A public key of this user that its own authorized_keys lets in: `ssh localhost` would be a way round the box."""
    ssh = os.path.join(box.users()[-1], ".ssh")
    try:
        with open(os.path.join(ssh, "authorized_keys"), encoding="utf-8", errors="replace") as fh:
            let_in = fh.read()
        for n in sorted(os.listdir(ssh)):
            if n.endswith(".pub"):
                with open(os.path.join(ssh, n), encoding="utf-8", errors="replace") as fh:
                    key = fh.read().split()[1:2]
                if key and key[0] in let_in:
                    return n
    except OSError:
        pass
    return ""


def doctor_rows(cfg, row):
    if not box.on(cfg):
        row("INFO", "box", "off: workers and suites run in today's sandbox (config box=on tries the new one)")
        return
    why = probe(cfg)
    row("FAIL" if why else "OK", "box", f"no worker, verify command or suite starts: {why}" if why else "stands (a tiny run was tried)")
    ports = listeners()
    row("INFO", "box: local ports", f"in reach of every box, each needs its own login: {', '.join(map(str, ports))}" if ports else "none")
    key = own_door()
    row("WARN" if key else "OK", "box: ssh to itself", f"~/.ssh/authorized_keys lets in this user's own key {key}: remove that line" if key
        else "no key of this user opens this machine")
