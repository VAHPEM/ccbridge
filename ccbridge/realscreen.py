# -*- coding: utf-8 -*-
"""The server of the user's real screen (`desk.REAL`, `labhand.desktop --real-only`) for a worker in the box: it runs OUTSIDE the worker's
box, started by the runner, and the worker reaches it by one socket with the lab's relay (`labside.Lab`, `lab_relay.py`). The worker's box
gets that socket's folder and nothing of the user's session. With the box off the worker starts the server itself (`desk.real_entry`).

It has no box of its own: labhand's guard must read `/proc/PID/exe` of the user's programs, which the kernel refuses from one. What limits it
instead is `real_seal.py`, and this: only `--real-only` starts here (no tool that starts a program or names a file), its command
comes from `desk.look()` alone, its environment is a short list, and it does not start when the worker's box could write its code
(`exposed`). Whatever is missing: BoxError, and the job does not start."""
import ast
import glob
import os
import re
import subprocess
import time

from . import box, desk, labcheck, labside, proctree, reqbg_bwrap

SEAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_seal.py")
MOST = 2 ** 20              # bytes of one request; the longest text of `ui_type` is far below
UNIX = 1                    # AF_UNIX, the one family its filter leaves
LET_GO_S = 5.0              # what labhand's helper gets to release keys and buttons once its server is gone
# setuptools' other line, in every environment that has it and in the system's packages: it adds no folder
DISTUTILS = re.compile(r"import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os\.environ\.get\(var, '(local|stdlib)'\) == 'local'; "
                       r"enabled and __import__\('_distutils_hack'\)\.add_shim\(\);?")
VIRTUALENV = "import _virtualenv"    # virtualenv's and older uvs' line: a patch for distutils' settings beside it, it adds no folder
FINDER = re.compile(r"import (__editable___\w+_finder); \1\.install\(\);?")     # an editable install's `.pth` line, as setuptools writes it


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


def _importable(name):
    """Whether Python can import by an entry of this name in a folder of its path (a checkout has much else: `.git`, notes, data)."""
    stem, dot, _ = name.partition(".")
    return stem.isidentifier() and (not dot or name.endswith((".py", ".pyc", ".so")))


def _links(top, seen, every=False):
    """Each link below the folder `top`, and below the folders those lead to: the ones Python can import by, or `every`. `seen`: the real
    folders done. A link is given out before it is followed, so `exposed` refuses one to `/` or the home before that is read."""
    todo = [os.path.realpath(top)]
    while todo:
        at = todo.pop()
        if at in seen:
            continue
        seen.add(at)
        try:
            with os.scandir(at) as it:
                found = [e for e in it if every or _importable(e.name)]
        except OSError:                     # no folder, or closed to the server too
            continue
        for e in found:
            link = e.is_symlink()
            if link:
                yield e.path
            try:
                if e.is_dir():
                    todo.append(os.path.realpath(e.path) if link else e.path)
            except OSError:                 # a loop: `steps` refused it
                pass


def _sites(venv):
    """The folders whose `.pth` files the environment's Python reads: its own, and the system's when `pyvenv.cfg` lets them in."""
    def under(top, *ways):
        return [d for w in ways for d in sorted(glob.glob(os.path.join(glob.escape(top), w)))]
    out = under(venv, "lib*/python*/site-packages")
    try:
        with open(os.path.join(venv, "pyvenv.cfg"), encoding="utf-8", errors="surrogateescape") as fh:
            keys = {k.strip().lower(): v.strip().lower() for k, _, v in (line.partition("=") for line in fh if "=" in line)}
    except OSError:
        keys = {}
    if keys.get("include-system-site-packages", "true") == "true":       # missing: Python lets them in
        for p in desk._bases(venv):
            out += under(os.path.dirname(os.path.dirname(p)), "lib*/python*/site-packages", "lib/python*/dist-packages",
                         "local/lib/python*/*-packages")
    return list(dict.fromkeys(out))


def _pth(site):
    """[(file, line)] of the `.pth` files in `site`, without comments. Newer Pythons end a line at more characters than older ones: both ways."""
    out = []
    try:
        files = sorted(os.path.join(site, n) for n in os.listdir(site) if n.endswith(".pth"))
    except OSError:
        return out
    for f in files:
        try:
            with open(f, encoding="utf-8-sig", errors="surrogateescape") as fh:
                text = fh.read()
        except OSError:                     # Python passes over it as well
            text = ""
        out += [(f, x.rstrip()) for x in dict.fromkeys([*text.split("\n"), *text.splitlines()]) if x.strip() and not x.startswith("#")]
        out.append((f, ""))
    return out


def _hooked(f, line, tops):
    """What the `import` line of the `.pth` file `f` adds: the absolute paths in the text of setuptools' finder (its MAPPING, its NAMESPACES),
    there or not. What any other such line adds cannot be told from its text: BoxError."""
    m = FINDER.fullmatch(line)
    if not m:
        raise box.BoxError(f"{f} runs a line at each start of the real screen's server, and what it adds to its code is not known: {line[:200]}")
    for t in tops:
        try:
            with open(os.path.join(t, m[1] + ".py"), "rb") as fh:
                tree = ast.parse(fh.read())
        except (OSError, SyntaxError, ValueError):      # Python passes over it as well
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("/") and "\0" not in n.value:
                yield n.value


def code_paths():
    """Everything the server's code comes from, as it is spelled: the registered program (it names the environment), the environment, that
    one's Python, labhand, ours; what `.pth` files, an editable install's finder and checkouts add, there or not yet; the links inside of all."""
    python, venv, package, why = desk.look()
    if why:
        raise box.BoxError(why)
    yield from (labcheck.program((labcheck.registered() or {}).get("command")) or venv, venv, python, package, SEAL, labside.RELAY, box.PYTHON)
    sites, seen = _sites(venv), set()
    tops, added, imports = labside.checkouts(venv), list(sites), []
    for p in desk._bases(venv):
        top = os.path.dirname(os.path.dirname(p))
        yield p
        if os.path.basename(os.path.dirname(p)) == "bin":
            yield from desk._parts(top)
            tops += [d for w in ("", "/lib-dynload") for d in glob.glob(os.path.join(glob.escape(top), "lib*", "python*") + w)]
    for site in sites:
        for f, line in _pth(site):
            if not line:
                yield f
            elif line.startswith(("import ", "import\t")):
                imports += [] if line == VIRTUALENV or DISTUTILS.fullmatch(line) else [(f, line)]
            elif "\0" not in line:          # as Python's `site` reads it, `..` taken off the spelling, and as the kernel does, after the links
                added += [os.path.abspath(os.path.join(site, line)), os.path.join(site, line)]
    tops += added + [p for f, line in imports for p in _hooked(f, line, added)]
    for top in (venv, package):
        yield from _links(top, seen, every=True)
    for top in dict.fromkeys(tops):
        yield top
        yield from _links(top, seen)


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
