# -*- coding: utf-8 -*-
"""The server of the user's real screen (`desk.REAL`, `labhand.desktop --real-only`) for a worker in the box: it runs OUTSIDE the worker's
box, started by the runner, and the worker reaches it by one socket with the lab's relay (`labside.Lab`, `lab_relay.py`). The worker's box
gets that socket's folder and nothing of the user's session. With the box off the worker starts the server itself (`desk.real_entry`).

It has no box of its own: labhand's guard must read `/proc/PID/exe` of the user's programs, which the kernel refuses from one. What limits it
instead is `real_seal.py`, and this: only `--real-only` starts here (no tool that starts a program or names a file), its command
comes from `desk.look()` alone, its environment is a short list, and it does not start when the worker's box could write its code
(`exposed`). Whatever is missing: BoxError, and the job does not start."""
import glob
import os
import subprocess
import time

from . import box, desk, labcheck, labside, proctree, reqbg_bwrap

SEAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_seal.py")
MOST = 2 ** 20              # bytes of one request; the longest text of `ui_type` is far below
UNIX = 1                    # AF_UNIX, the one family its filter leaves
LET_GO_S = 5.0              # what labhand's helper gets to release keys and buttons once its server is gone


def env_of(env):
    """The whole environment of the server: nothing of the runner's but labhand's block of a test run (it can only close the way)."""
    import pwd
    me = pwd.getpwuid(os.getuid())
    out = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": me.pw_dir, "USER": me.pw_name, "LOGNAME": me.pw_name, "PYTHONDONTWRITEBYTECODE": "1"}
    return {**out, **desk.block(env), **desk.block(os.environ)}


def command(door, parent):
    """The argv that serves the open socket `door`: the limits, the relay, and for each session the limits and the server."""
    entry = desk.real_entry()
    if not entry:
        raise box.BoxError(desk.no_real() or "no real screen")
    try:
        code = reqbg_bwrap.bpf(families=(UNIX,)).hex()
    except RuntimeError as e:
        raise box.BoxError(str(e)) from e
    limits = [box.PYTHON, "-I", "-S", SEAL]
    return [*limits, str(parent), str(door), code, box.PYTHON, "-I", "-S", labside.RELAY, "--serve", f"{door}:{MOST}",
            *limits, "0", "-", code, entry["command"], *entry["args"]]


def code_paths():
    """Everything the server's code comes from, as it is spelled: the registered program (it names the environment), the environment, that
    one's Python, what `.pth` files and checkouts add, labhand, the links inside of both, ours."""
    python, venv, package, why = desk.look()
    if why:
        raise box.BoxError(why)
    out = [labcheck.program((labcheck.registered() or {}).get("command")) or venv, venv, python, package, SEAL, labside.RELAY, box.PYTHON, *labside.checkouts(venv)]
    for p in desk._bases(venv):
        top = os.path.dirname(os.path.dirname(p))
        out += [p] + (desk._parts(top) if os.path.basename(os.path.dirname(p)) == "bin" else [])
    for f in glob.glob(os.path.join(glob.escape(venv), "lib", "python*", "site-packages", "*.pth")):
        with open(f, encoding="utf-8", errors="surrogateescape") as fh:
            lines = [os.path.join(os.path.dirname(f), x.strip()) for x in fh if x.strip() and not x.startswith(("#", "import ", "import\t"))]
        out += [x for x in lines if os.path.exists(x)]
    for top in (venv, package):
        out += [e for at, dirs, files in os.walk(top) for e in (os.path.join(at, n) for n in dirs + files) if os.path.islink(e)]
    return list(dict.fromkeys(out))


def steps(path):
    """Every place the kernel passes on its way along `path`, each by its real folder: whoever can write one of them can send the path
    elsewhere, wherever it ends now. The last one is where it ends."""
    at, todo, links = "/", os.path.join(os.getcwd(), path).split("/")[::-1], 0
    while todo:
        name = todo.pop()
        if name in ("", "."):
            continue
        if name == "..":
            at = os.path.dirname(at)
            continue
        place = os.path.join(at, name)
        yield place
        try:
            to = os.readlink(place)
        except OSError:                     # no link
            at = place
            continue
        links += 1
        if links > 40:                      # the kernel's own limit: nothing starts by this path
            raise box.BoxError(f"{path}: too many links")
        at = "/" if to.startswith("/") else at
        todo += to.split("/")[::-1]


def exposed(b, folder):
    """Why the server may not start beside the worker's box `b`: the box could write its code or its socket's `folder`, or a link on the way
    to them (each session starts the server anew by the same path); "" when none of it."""
    writes = [os.path.realpath(w) for w in b.write if w]
    for p in [*code_paths(), folder]:
        real = os.path.realpath(p)
        way = {real, *steps(p)}
        if bad := next((w for w in writes if box.under(w, real) or any(box.under(x, w) for x in way)), ""):
            return f"{p} belongs to the server of the real screen, and this worker can write {bad}"
    return ""


class Side(labside.Lab):
    """One job's server of the real screen; `worker` is its box, made and not started yet. `start` and the socket are the lab's."""
    WHAT, LOG, worker = "the real screen's server", "real.log", None

    def _made(self):
        if self.worker is None:
            raise box.BoxError("the worker's box is not known")
        if why := exposed(self.worker, self.folder):
            raise box.BoxError(why)

    def _popen(self, made, door, env, **kw):
        return subprocess.Popen(command(door, os.getpid()), cwd="/", env=env_of(env), pass_fds=[door], **kw)

    def stop(self):
        """The relay first: the server dies with it (`real_seal.DEATHSIG`), and labhand's helper sees that, lets go of what it holds
        down and ends. Then whatever is left of them."""
        if self.p:
            table = proctree.ps_table() or {}
            left = {pid: proctree._start(table[pid]) for pid in proctree.members(table, self.p.pid, None)}
            self.p.kill()

            def alive(now=None):
                now = proctree.ps_table() if now is None else now
                return {pid for pid, start in left.items() if pid in (now or {}) and proctree._start(now[pid]) == start}
            proctree.wait_for(lambda: not alive(), time.time() + LET_GO_S)
            if alive():
                proctree.kill_found(alive)
        super().stop()
