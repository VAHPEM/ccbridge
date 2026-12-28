#!/usr/bin/python3 -I
# -*- coding: utf-8 -*-
"""ccb-helper: the few things about lab machines and models that need root, for people who are not in `libvirt` or `docker`
(docs/design/STORE.md 3.2). Installed by switch.sh, owned by root, run as root by ccb-helper.service.

    ccb-helper lab start|stop|snapshot|revert MACHINE
    ccb-helper model start|stop|state NAME

- **Fixed verbs.** A request is three words. Each is looked up here; none becomes a part of a shell's command line, and a machine or a model is
  one that the administrator wrote into /etc/ccb-helper.json:
      {"machines": {"MACHINE": {"domain": "libvirt's name", "hold": "ccbridge's name for it"}},
       "models": {"NAME": {"unit": "x.service", "hold": "the card's name in ccbridge"}}}
  `domain` and `hold` are the name itself when they are left out. Without the file there is no machine and no model.
- **Who asks** says the kernel (SO_PEERCRED), never the request.
- **Who holds it** says the core, asked for each request that changes something: what a job of somebody else holds is not touched, a person who is
  paused or unknown gets nothing, and a core that does not answer is a no. The core's program runs as `factory`, never as root.
- `snapshot` makes a new one with the time in its name and removes none; `revert` goes back to the newest (libvirt's current one).
One request at a time: no two verbs meet on one machine. Standard library only; it imports nothing of ccbridge's, which `factory` can write."""
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import time

SOCKET = "/run/ccb-helper/helper.sock"
CONFIG = "/etc/ccb-helper.json"
APP = "/srv/factory/app/ccbridge"
CORE, GROUP = "factory", "people"
VERBS = {"lab": ("start", "stop", "snapshot", "revert"), "model": ("start", "stop", "state")}
READS = {("model", "state")}
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,63}\Z")
UNIT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]{0,99}\.service\Z")
VIRSH = ("/usr/bin/virsh", "-c", "qemu:///system")
SYSTEMCTL = ("/usr/bin/systemctl",)
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
LIMIT = 300                             # s for one program
MOST = 1000                             # bytes of a request


class No(Exception):
    """Why nothing was done."""


# --- the administrator's list -------------------------------------------------------------------------------------------
def load():
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, encoding="utf-8") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise No(f"{CONFIG} is not root's alone to write")
        try:
            d = json.load(fh)
        except ValueError:
            raise No(f"{CONFIG} is no JSON") from None
    if not isinstance(d, dict):
        raise No(f"{CONFIG} must hold a JSON object")
    return d


def known(cfg, kind, name):
    """-> (libvirt's or systemd's name, the name of what is held)"""
    rows = cfg.get("machines" if kind == "lab" else "models")
    if not NAME.match(name) or not isinstance(rows, dict) or name not in rows:
        raise No(f"the administrator has written no {'machine' if kind == 'lab' else 'model'} {name[:64]!r} into {CONFIG}")
    row = rows[name] if isinstance(rows[name], dict) else {}
    real = row.get("domain", name) if kind == "lab" else row.get("unit", f"{name}.service")
    hold = row.get("hold", name)
    if not isinstance(real, str) or not (NAME if kind == "lab" else UNIT).match(real) or not isinstance(hold, str) or not NAME.match(hold):
        raise No(f"the row of {name} in {CONFIG} cannot be used")
    return real, hold


# --- the core -------------------------------------------------------------------------------------------------------------
def ask_core(uid, hold):
    """{"person", "held": [persons]} as the core says it, its program run as `factory` with nothing of root's."""
    argv = ["/usr/bin/python3", "-m", "ccbridge.factory_core", "holder", str(uid), hold]
    try:
        p = subprocess.run(argv, cwd=APP, env=dict(ENV, HOME="/srv/factory", CCBRIDGE_HOME="/srv/factory"), user=CORE, group=CORE, extra_groups=[],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, start_new_session=True)
        d = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("held"), list):
        raise No("the core does not say who holds it: nothing was done")
    return d


def allowed(uid, hold, ask, reads=False):
    d = ask(uid, hold)
    me = d.get("person")
    if not isinstance(me, str) or not me:
        raise No(str(d.get("why") or "this account is no active person here")[:200])
    others = sorted({str(x) for x in d["held"] if x != me})
    if others and not reads:
        raise No(f"{hold} is held by a job of {', '.join(others)[:100]}: nothing was done")
    return me


# --- the verbs --------------------------------------------------------------------------------------------------------------
def run(argv):
    try:
        p = subprocess.run(argv, env=ENV, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=LIMIT)
    except (OSError, subprocess.SubprocessError) as e:
        raise No(f"{os.path.basename(argv[0])}: {type(e).__name__}") from None
    out = " ".join((p.stdout + " " + p.stderr).split())[:400]
    return p.returncode, out


def command(kind, op, real):
    if kind == "model":
        return [*SYSTEMCTL, {"start": "start", "stop": "stop", "state": "is-active"}[op], "--", real]
    if op == "snapshot":
        return [*VIRSH, "snapshot-create-as", "--domain", real, "--name", time.strftime("ccb-%Y%m%d-%H%M%S"), "--atomic"]
    if op == "revert":
        return [*VIRSH, "snapshot-revert", "--domain", real, "--current"]
    return [*VIRSH, {"start": "start", "stop": "destroy"}[op], "--domain", real]


def serve_one(uid, words, ask=ask_core):
    """-> (did it work, what to say)"""
    if not isinstance(words, list) or len(words) != 3 or not all(isinstance(w, str) for w in words) or words[1] not in VERBS.get(words[0], ()):
        raise No("unknown verb: lab start|stop|snapshot|revert MACHINE, model start|stop|state NAME")
    kind, op, name = words
    real, hold = known(load(), kind, name)
    who = allowed(uid, hold, ask, (kind, op) in READS)
    code, out = run(command(kind, op, real))
    if (kind, op) in READS:
        return True, out or "unknown"
    print(f"{who} (uid {uid}): {kind} {op} {name}: {'done' if code == 0 else 'failed'}", file=sys.stderr, flush=True)
    return code == 0, out or ("done" if code == 0 else "failed")


def answer(sock, ask=ask_core):
    _pid, uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    sock.settimeout(5)
    data, end = b"", time.monotonic() + 5
    while not data.endswith(b"\n") and len(data) <= MOST and time.monotonic() < end:
        part = sock.recv(MOST)
        if not part:
            break
        data += part
    try:
        if len(data) > MOST or not data.endswith(b"\n"):
            raise No("that is no request")
        try:
            words = json.loads(data)
        except (ValueError, RecursionError):
            raise No("that is no request") from None
        ok, text = serve_one(uid, words, ask)
    except No as e:
        ok, text = False, str(e)
    sock.sendall(json.dumps({"ok": ok, "text": text}).encode() + b"\n")


def serve():
    import grp
    if os.path.lexists(SOCKET):
        os.unlink(SOCKET)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    os.umask(0o177)
    s.bind(SOCKET)
    os.chown(SOCKET, 0, grp.getgrnam(GROUP).gr_gid)
    os.chmod(SOCKET, 0o660)
    s.listen(16)
    while True:
        c, _ = s.accept()
        with c:
            try:
                answer(c)
            except Exception as e:  # noqa: BLE001 - one caller's line; the next one is served
                print(f"a request failed: {type(e).__name__}: {e}"[:300], file=sys.stderr, flush=True)


def ask_helper(words):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(LIMIT + 60)
            s.connect(SOCKET)
            s.sendall(json.dumps(words).encode() + b"\n")
            data = b""
            while part := s.recv(65536):
                data += part
        d = json.loads(data)
    except (OSError, ValueError) as e:
        print(f"ccb-helper: {getattr(e, 'strerror', None) or 'no answer'}", file=sys.stderr)
        return 1
    print(d["text"], file=sys.stdout if d["ok"] else sys.stderr)
    return 0 if d["ok"] else 1


def main(argv):
    if argv == ["serve"]:
        return serve()
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    return ask_helper(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
