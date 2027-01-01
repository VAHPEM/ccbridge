# -*- coding: utf-8 -*-
"""The box (docs/design/STORE.md, section 3): every process that runs what a worker wrote starts through `popen` here when config
`store` or `box` is "on" (`on`); with both off nobody calls it and today's code runs unchanged.

An ALLOW-list under bubblewrap: the disk read-only, then /run, /tmp, /srv, the backup, the home and the ccbridge home H empty, then the needed
bound back. Order is precedence (the last mount wins): tools, own folders, git (read-only again), what stays hidden inside them.
The last step inside is `box_seal.py`; it reports on a pipe, so `popen` returns only when the box stands, else BoxError: nothing ever
starts without its box. `Popen.pid` is bwrap's; `pid(p)` the program's own, the one to interrupt (bwrap dies of a SIGINT, and all with it).
Both are the machine's numbers, also for a box with a pid namespace of its own, where the program calls itself 2.

Who gets which: `worker`, `checked` (a verify command, a demo), `helper` (beacon's `propose`, which runs a verify), `suite`, `reqbg`; the
lab's box is `labside.py`, the login in a worker's box `box_login.py`. Standard library only; config imports this at every start: keep it light."""
import os
import select
import subprocess
import sys
import time

from . import box_bind, config, corehome
from .box_bind import under

BWRAP = "/usr/bin/bwrap"                # by path: PATH is the caller's
PYTHON = "/usr/bin/python3"             # the seal's: a system one, visible in every box
SEAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "box_seal.py")
SEAL_IN = "/run/ccbridge-box/seal.py"
START_S = 60.0                          # a box stands in about 0.05 s; a very busy machine
ROOM = {"/tmp": 4 * 2 ** 30, "/var/tmp": 4 * 2 ** 30}     # bytes; without a size a tmpfs may fill half of the machine's memory
EMPTY = ("/run", "/tmp", "/var/tmp", "/srv", "/backup", "/mnt", "/media", "/etc/rancher")       # the last: k3s' admin login
UNSET = ("DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
         "SSH_AUTH_SOCK", "SSH_AGENT_PID", "GPG_AGENT_INFO", "DOCKER_HOST", "LIBVIRT_DEFAULT_URI", "TMUX", "TMUX_TMPDIR", "TMPDIR")
HOLDS = {"docker": "/run/docker.sock", "libvirt": "/run/libvirt/libvirt-sock"}      # a hold's one socket (as good as root)
HOME_TOOLS = ("venvs", ".local/bin", ".local/lib", ".local/share/claude", ".local/share/uv", ".local/share/ccbridge", ".cache/ccbridge", ".gitconfig")
CACHES = (".cache/uv", ".cache/pip", ".local/share/uv")     # readable; what is written there (uvx: a tool) is thrown away with the box
# never bound, whoever names them (a config, a link a worker left): below the home, below H
SECRET_HOME = (".ssh", ".gnupg", ".config", ".docker", ".kube", ".labhand", ".mast", ".local/share/keyrings", ".claude", ".claude.json")
SECRET_H = ("store", "spool", "term", "orch", "askq", "overview", "config.json", "lab", "app", "logs", "jobs", "run",
            "mast-stage", "lab-quarantine", "accounts", "accounts.json", "accounts.lock")
SECRET_LINKS = (".env", ".ssh_keys")    # of config `worktree_links`: keys, not in the box


class BoxError(OSError):
    """The box cannot be made: the start is refused (an OSError, as any program that did not start)."""


def on(cfg=None):
    cfg = cfg or config.load()
    return "on" in (cfg.get("store"), cfg.get("box"))


def check_config(cfg):
    v = {True: "on", False: "off"}.get(cfg["box"], cfg["box"]) if isinstance(cfg["box"], (bool, str)) else None
    if v not in ("on", "off"):
        raise SystemExit("ccbridge: box must be on or off")
    cfg["box"] = v
    t = cfg["box_tools"]
    if not isinstance(t, list) or not all(isinstance(x, str) and x.startswith(("/", "~/")) for x in t):
        raise SystemExit("ccbridge: box_tools must be a list of absolute paths")
    for x in t:
        if secret(os.path.expanduser(x)):
            raise SystemExit(f"ccbridge: box_tools: {x} would show the box what it hides")


# --- paths -------------------------------------------------------------------------------------------------------------
def users():
    """The user's home: by $HOME and by the password database (the suite sets another $HOME)."""
    import pwd
    out = [os.path.expanduser("~")]
    try:
        out.append(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        pass
    return list(dict.fromkeys(os.path.realpath(u) for u in out if os.path.realpath(u) != "/"))


def homes():
    return list(dict.fromkeys(os.path.realpath(h) for h in [str(config.home())] + [os.path.join(u, ".ccbridge") for u in users()]))


def secret(p):
    """True when a bind of `p` would show something the box hides: `p` is a hidden place, lies in a secret one, or holds one."""
    p = os.path.realpath(p)
    if any(under(p, x) for x in corehome.for_suites()):
        return False
    hidden = [os.path.join(u, x) for u in users() for x in SECRET_HOME] + [os.path.join(h, x) for h in homes() for x in SECRET_H]
    hidden = [os.path.realpath(x) for x in hidden]
    return any(under(p, x) or under(x, p) for x in hidden) or any(under(x, p) for x in list(EMPTY) + users() + homes()) \
        or any(under(p, x) for x in ("/run", "/srv", "/backup", "/etc/rancher"))


def git_parts(tree):
    """(the repository's `.git` folder, the tree's `.git` file or None) of the working tree at or above `tree`; (None, None) without one.
    Read from the files, checked: a `.git` file somebody planted opens nothing but a real repository that names this tree back."""
    d = os.path.realpath(tree)
    while not os.path.lexists(os.path.join(d, ".git")):
        if os.path.dirname(d) == d:
            return None, None
        d = os.path.dirname(d)
    p = os.path.join(d, ".git")
    if os.path.islink(p):
        return None, None
    if os.path.isdir(p):
        return p, None
    try:
        with open(p, encoding="utf-8") as fh:
            own = os.path.realpath(os.path.join(d, fh.read(4096).partition("gitdir:")[2].strip()))
        with open(os.path.join(own, "gitdir"), encoding="utf-8") as fh:
            back = os.path.realpath(os.path.join(own, fh.read(4096).strip()))
        common = os.path.dirname(os.path.dirname(own))
    except (OSError, ValueError):
        return None, None
    real = back == p and os.path.basename(os.path.dirname(own)) == "worktrees" and os.path.isdir(os.path.join(common, "objects"))
    return (common, p) if real and not secret(common) else (None, None)


def links(tree, cfg):
    """What the tree's links to the main checkout point at (config `worktree_links`: `.venv`, `node_modules`), never a key file. Taken
    from the main checkout, not from the link: a worker can point its own link anywhere."""
    common, gitfile = git_parts(tree)
    if not gitfile:
        return []
    main = os.path.dirname(common)
    return [os.path.join(main, n) for n in cfg.get("worktree_links") or []
            if os.path.basename(n) not in SECRET_LINKS and os.path.islink(os.path.join(os.path.dirname(gitfile), n))]


def tools(cfg):
    """`{tools}`: the programs, read-only."""
    us = users()
    out = [str(config.repo_root()), config.expand(cfg.get("beacon_home") or "")] + [os.path.join(u, x) for u in us for x in HOME_TOOLS]
    out += [str(config.home() / "review_check")] + corehome.for_suites()[:1]
    for p in (sys.prefix, sys.base_prefix, os.path.dirname(os.path.dirname(os.path.realpath(sys.executable)))):
        if any(under(os.path.realpath(p), u) for u in us):
            out.append(p)
    return [p for p in out if p and not secret(p)] + [config.expand(x) for x in cfg.get("box_tools") or []]


def tree_ok(tree):
    """`tree`, unless it holds a hidden place (a task that works in the home itself): BoxError."""
    if not tree or secret(tree):
        raise BoxError(f"{tree} holds what the box hides: work in a folder of its own, or in a worktree")
    return tree


# --- a box -------------------------------------------------------------------------------------------------------------
class Box:
    """What one box shows: `read` / `write` paths, `trees` (working trees: their git is read-only), `hide` (folders inside `write` that
    stay empty), `files` ({path inside: text}), `at` ([(outside, inside)] read-only binds to another place), `links` ({path: target})."""

    def __init__(self, cfg, read=(), write=(), trees=(), hide=(), at=(), sockets=(), tool_paths=None, strict=False,
                 pids=False, room=""):
        self.room = room      # a demonstration's folder on the disk, $CCB_ROOM (`demo_room`)
        self.tools = list(tools(cfg) if tool_paths is None else tool_paths)
        self.read, self.write, self.trees, self.hide = list(read), list(write), list(trees), list(hide)
        self.files, self.at, self.symlinks = {}, list(at), {}
        self.sockets, self.strict = list(sockets), strict       # strict: a REQ run, today's limits on top (`reqbg_bwrap`)
        self.pids = pids        # a pid namespace of its own: the kernel ends every process with the box, detached ones too (`ended`)

    def argv(self, cwd, seal_fd, data):
        """bwrap's arguments up to `--`. `data(text)` -> an fd bwrap reads `text` from. A path that is not there is left out."""
        out = [BWRAP, "--unshare-ipc"] + ([] if self.strict else ["--die-with-parent"])      # a REQ run's `cmd &` outlives it, as today

        def bind(how, *paths):
            for p in paths:
                if p and os.path.exists(p):
                    real = os.path.realpath(p)
                    for place in box_bind.places(out, p):       # its other spelling too, unless a link in the box leads there
                        out.extend([how, real, place])
        out += (["--unshare-pid"] if self.pids else []) + ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        if self.strict:
            from . import reqbg_bwrap
            import glob
            out[1:1] = ["--unshare-user", "--disable-userns", "--unshare-pid", "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL"]
            bind("--dev-bind", *sorted(p for g in reqbg_bwrap.GPUS for p in glob.glob(g)))
        for d in list(dict.fromkeys([d for d in EMPTY if os.path.isdir(d)] + users() + [h for h in homes() if os.path.isdir(h)])):
            out += (["--size", str(ROOM[d])] if d in ROOM and _can("--size") else []) + ["--tmpfs", d]
        dns = os.path.realpath("/etc/resolv.conf")
        if dns.startswith("/run/"):
            bind("--ro-bind", dns)
        bind("--ro-bind", *self.tools)
        for c in [os.path.join(u, x) for u in users() for x in CACHES]:
            if os.path.isdir(c):
                out += ["--overlay-src", c, "--tmp-overlay", c] if _can("--tmp-overlay") else ["--ro-bind", c, c]
        bind("--ro-bind", *self.read)
        bind("--bind", *self.write, self.room)
        out += ["--setenv", "CCB_ROOM", self.room] if self.room else []
        for t in self.trees:
            common, gitfile = git_parts(t)
            bind("--ro-bind", common, gitfile)
        for d in self.hide:
            for place in box_bind.places(out, d) if os.path.isdir(d) else []:      # hidden under both spellings
                out += ["--tmpfs", place, "--remount-ro", place]
        for src, dest in self.at:
            out += ["--ro-bind", src, dest]
        for path, text in self.files.items():
            out += ["--perms", "0600", "--file", str(data(text)), path]
        for path, target in self.symlinks.items():
            out += ["--symlink", target, path]
        bind("--bind", *self.sockets)
        if self.strict:
            out += ["--dir", reqbg_bwrap.MARK]
        with open(SEAL, encoding="utf-8") as fh:
            out += ["--ro-bind-data", str(data(fh.read())), SEAL_IN]
        for k in UNSET:
            out += ["--unsetenv", k]
        if self.strict:
            out += ["--seccomp", str(data(reqbg_bwrap.bpf()))]
        return out + ["--chdir", os.path.realpath(cwd), "--", PYTHON, "-I", "-S", SEAL_IN, str(seal_fd)]


_HELP = []


def _can(option):
    """True when this bwrap knows `option`: `--tmp-overlay` (0.11) lays a throw-away layer over a folder, `--size` (0.9) limits a tmpfs."""
    if not _HELP:
        try:
            _HELP.append(subprocess.run([BWRAP, "--help"], capture_output=True, text=True, timeout=20).stdout)
        except (OSError, subprocess.SubprocessError):
            _HELP.append("")
    return option in _HELP[0].split()


def popen(box, cmd, cwd=None, leader=False, keep=(), start=None, **kw):
    """`subprocess.Popen` of the list `cmd` in `box`, once the box stands; BoxError when it cannot. `leader`: `cmd` leads a session of its
    own (`pid(p)` is then also its process group); always so in a pid namespace of its own, where it would else be in session and group 0,
    whose leaders are outside. `keep`: open files the program gets. `start`: in place of `subprocess.Popen` (`suite_scope`)."""
    if not os.access(BWRAP, os.X_OK):
        raise BoxError(f"no {BWRAP}, and nothing starts without its box: sudo apt install bubblewrap")
    from .reqbg_bwrap import STARTS, say_again
    for left in reversed(range(STARTS)):
        p, said, own, first = _start(box, cmd, cwd or os.getcwd(), leader, keep, kw, start or subprocess.Popen)
        if said.startswith("ok "):
            p.box_pid, p.box_first = own, first
            return p
        words = _end(p)
        if said or not left or p.returncode != 1:            # bwrap's own failure, before the program: a mount that went (`STARTS`)
            raise BoxError(f"the box did not start: {said[3:] if said.startswith('no ') else said}" if said else box_bind.refusal(p.returncode, words))
        say_again(kw)


def _start(box, cmd, cwd, leader, keep, kw, start):
    """One start. -> (the process, the seal's line, the program's pid on this machine, an open pidfd of the first process of the box's own
    pid namespace or None)"""
    import socket
    fds = []

    def data(text):
        fd = os.memfd_create("ccbridge-box")
        fds.append(fd)
        left = memoryview(text if isinstance(text, bytes) else text.encode("utf-8"))
        while left:
            left = left[os.write(fd, left):]
        os.lseek(fd, 0, os.SEEK_SET)
        return fd
    r, w = socket.socketpair()
    r.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)      # who writes: the kernel tells the pid as THIS pid namespace counts it
    p = None
    try:
        argv = box.argv(cwd, w.fileno(), data) + ["2" if box.pids else "1" if leader else "0"] + [os.fspath(c) for c in cmd]
        p = start(argv, cwd=cwd, pass_fds=[w.fileno(), *keep] + fds, **kw)
    except OSError as e:
        raise BoxError(f"the box did not start: {e}") from e
    finally:
        for fd in fds:
            os.close(fd)
        w.close()
        if not p:
            r.close()
    try:
        return (p, *_said(p, r))
    except BaseException:
        _end(p)
        raise
    finally:
        r.close()


def _said(p, r):
    """(the seal's one line, its pid here, the pidfd it sent or None); "" when bwrap ended without one."""
    import socket
    import struct
    got, end, ended, own, first = b"", time.monotonic() + START_S, False, None, None
    while b"\n" not in got:
        if time.monotonic() > end:
            return f"no no word from it in {START_S:g} s", None, None
        if select.select([r], [], [], 0.2)[0]:
            part, more, _, _ = r.recvmsg(4096, socket.CMSG_SPACE(12) + socket.CMSG_SPACE(4), socket.MSG_CMSG_CLOEXEC)
            for level, kind, raw in more:
                if (level, kind) == (socket.SOL_SOCKET, socket.SCM_CREDENTIALS):
                    own = struct.unpack("3i", raw)[0]
                elif (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                    first = open(struct.unpack("i", raw)[0], "rb", buffering=0)
            if not part:
                break
            got += part
        elif ended:
            break
        else:                                   # ended: one more look, it may have said its line after the first
            ended = p.poll() is not None
    return got.decode("utf-8", "replace").strip(), own, first


def ended(p, seconds=30.0):
    """Wait until every process of `p`'s box is gone, once `p` itself has ended -> are they? Only a box with a pid namespace of its own
    knows (else True at once). bwrap ends first; the kernel then kills the namespace, whose first process ends as the last one."""
    first = getattr(p, "box_first", None)
    if first is None or first.closed:
        return True
    if not select.select([first], [], [], seconds)[0]:
        return False                            # still open: the next call asks again
    first.close()
    return True


def _end(p):
    """End `p`, close its pipes -> the last line that was in them (`box_bind.last_words`)."""
    try:
        p.wait(timeout=1)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    words = box_bind.last_words(p)
    for fh in (p.stdin, p.stdout, p.stderr):
        if fh:
            fh.close()
    return words


def pid(p):
    """The program's own pid on this machine, never the one it has inside (`p`'s when it runs without a box)."""
    return getattr(p, "box_pid", p.pid)


# --- who gets which ----------------------------------------------------------------------------------------------------
def task(tid):
    """A task's data, {} when there is none. BoxError when the store does not answer: a box without the tree it is for is none."""
    if not isinstance(tid, str) or not tid or "/" in tid or tid.startswith("."):
        return {}
    from . import store, tasks
    try:
        d = tasks.Task(config.tasks_dir() / tid).data
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}
    except store.StoreError as e:
        raise BoxError(str(e)) from e


def _tasks():
    """(id, data) of the tasks on the lists, the newest first."""
    from . import store, tasks, watch_round
    try:
        with watch_round.one():             # store on: one question for all versions
            for t in reversed(list(tasks.all_tasks())):
                yield t.id, task(t.id)
    except store.StoreError as e:
        raise BoxError(str(e)) from e


def task_paths(tid):
    """What a box of task `tid` reads of the dossiers: its own; for a review also the tree under review and its reviews. -> (paths, trees)"""
    d = task(tid)
    if not d:
        return [], []
    out, trees, of = [str(config.tasks_dir() / tid)], [], d.get("review_of")
    impl = task(of)
    if impl:
        out += [str(config.tasks_dir() / of / x) for x in ("reviews", "spec.md")]     # spec.md: named by a review made with the box off
        wd = impl.get("workdir")
        if wd and not secret(wd):
            out.append(wd)
            trees.append(wd)
    return out, trees


def task_at(tree):
    """The id of the task whose working tree is `tree`, "" when none."""
    want = os.path.realpath(tree)
    for tid, d in _tasks():
        if d.get("workdir") and os.path.realpath(d["workdir"]) == want:
            return tid
    return ""


def run_tree(run):
    """The working tree of the beacon run in folder `run`: its task's, else its bare job's; "" when nobody knows it."""
    want = os.path.realpath(run)
    for _tid, d in _tasks():
        if d.get("beacon_run") and os.path.realpath(d["beacon_run"]) == want:
            return d.get("workdir") or ""
    from . import jobs
    return next((j.meta.get("cwd") or "" for j in (jobs.where("beacon_run", str(run)) or jobs.all_jobs()) if j.meta.get("beacon_run")
                 and os.path.realpath(j.meta["beacon_run"]) == want), "")


def worker(job, meta, cfg, login=None, lab=None, room=""):
    """A worker with beacon's watch, its tools and every verify they start. `login`: `box_login.Login`; `lab`: `labside.Lab`, `realscreen.Side` or None."""
    from . import box_login, desk
    H, cwd, run = config.home(), tree_ok(meta["cwd"]), meta.get("beacon_run")
    now = H / "logs" / "inbox" / job.id
    now.mkdir(parents=True, exist_ok=True, mode=0o700)
    read, trees = task_paths(meta.get("task"))
    read += desk.box_paths(meta, cfg)
    if cfg.get("store") == "on":            # there before its first file: one written later is seen in the box too
        (H / "public").mkdir(exist_ok=True, mode=0o700)
        read.append(str(H / "public"))    # what its read commands print (`store_public`); store off: one from before is stale
    b = Box(cfg, read=read + links(cwd, cfg) + [tree_ok(d) for d in meta.get("add_dirs") or []], write=[str(job.dir), str(now), run, cwd],
            trees=[cwd] + trees, hide=[os.path.join(run, "mast")] if run else [], room=room)
    if meta.get("settings_file"):
        b.read.append(meta["settings_file"])
    if not (meta.get("mast") or meta.get("allow_labhand") or meta.get("untrusted")):
        b.sockets = [HOLDS[h] for h in meta.get("holds") or [] if h in HOLDS]
    box_login.add(b, meta, login)
    if lab:
        b.read.append(lab.folder)
    return b


def checked(cfg, tree, cwd=None, room=""):
    """A verify command or a review's demo: it writes the tree it checks. `cwd`: where it starts, when that is not the tree."""
    read, trees = task_paths(task_at(tree_ok(tree)))
    return Box(cfg, read=read + links(tree, cfg) + ([cwd] if cwd and os.path.realpath(cwd) != os.path.realpath(tree) else []),
               write=[tree], trees=[tree] + trees, room=room)


def helper(cfg, tree, run, room=""):
    """beacon's helper process for an orchestrator's `propose`: it runs the verify and writes the ledger."""
    b = checked(cfg, tree, room=room)
    b.write.append(run)
    b.hide.append(os.path.join(run, "mast"))
    return b


def suite(cfg, wt):
    """A merge suite: it also reads the plugins' checkouts, whose tests run too. Its tests detach servers (sessions of their own): the pid
    namespace ends them with it, and so frees its /tmp. It keeps the times of its files from run to run (`box_bind.suite_times`)."""
    more = [config.expand(x) for x in (cfg.get("plugins") or {}).values() if isinstance(x, str) and x]
    return Box(cfg, read=[p for p in more if not secret(p)] + links(wt, cfg), write=[wt] + box_bind.suite_times(), trees=[wt], pids=True)


def reqbg(cfg, cwd, out):
    """A REQ background run: it reads the repository it starts in and Eureka's scratch, and writes its own folder `out`."""
    common, gitfile = git_parts(cwd)
    top = os.path.dirname(gitfile or common) if common else cwd
    return Box(cfg, read=[p for p in (top, cwd) if not secret(p)] + [str(config.home() / "scratch" / "eureka")], write=[out], trees=[cwd],
               strict=True)
