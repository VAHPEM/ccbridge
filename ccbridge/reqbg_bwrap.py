# -*- coding: utf-8 -*-
"""The sandbox of a REQ background run on Linux: bubblewrap (`reqbg_proc` runs ARGV through it there; macOS keeps
`reqbg_proc.profile`). Limits at least as strict as that profile's (docs/ARCHITECTURE.md "REQ background runs"):

- Files: the whole disk read-only, then an ALLOW-list for writes: /tmp, /var/tmp, `~/.cache`, the ccbridge home's
  scratch/ (minus scratch/orchestrator/) and logs/. Order is precedence (the last mount wins), as in the profile: a home
  inside a temp folder stays closed. TMPDIR adds nothing: the run's own caller sets it.
- Unreadable: a home's term/, ~/.ssh (an empty folder without permissions over each), the gate file. What is missing
  when a run starts is made first (`create`): only what is there can be covered, and a run may live for days.
- /run is an empty read-only tmpfs (Docker, libvirt, session bus, systemd, agents, Wayland, PipeWire ...) with the
  name server's file and the marker `MARK`, by which `reqbg_proc.confined` knows a run; nobody but root can make it
  outside. /dev is a minimal one plus the GPUs' compute nodes. Own pid namespace and /proc: no other process's
  environment, root or files, no signal to one.
- Unix sockets anywhere else (~/.cache, /tmp, abstract names, which belong to the shared network namespace): a seccomp
  filter (`bpf`) refuses every socket family but IPv4, IPv6 and netlink, and io_uring, which makes sockets unseen by it.
- `no_new_privs` (always set by bwrap) and no capabilities: setuid / setgid programs (sudo, pkexec, at, crontab) gain
  nothing. No further user namespaces.
- Network: the machine's own (as on macOS: TCP / UDP open, Ollama on localhost).

Taken from Claude Code's sandbox (read-only root, binds for the writable folders, a socket filter by seccomp) and
Flatpak (--unshare-pid, a filter for families and keyrings). Not taken: `--die-with-parent` (what a run leaves behind
with `cmd &` lives on, as on macOS; `reqbg_proc._linger` waits for it: bwrap's own pid 1 stays in the wrapper's session
until the last one is gone) and `--new-session` (it would leave the process group a stop signals; the wrapper has no
terminal to protect). Standard library only."""
import glob
import os
import select
import stat
import struct
import subprocess
import sys

BWRAP = "/usr/bin/bwrap"             # by path: PATH is the caller's
MARK = "/run/ccbridge-reqbg"
TEMP = ("/tmp", "/var/tmp")
GPUS = ("/dev/nvidia[0-9]*", "/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools", "/dev/nvidia-caps",
        "/dev/dri/renderD*", "/dev/kfd")
# where the desktop and the agents are: nothing behind them is reachable, so a program should not try
UNSET = ("DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY",
         "XAUTHORITY", "SSH_AUTH_SOCK", "GPG_AGENT_INFO", "DOCKER_HOST", "LIBVIRT_DEFAULT_URI", "TMUX", "TMUX_TMPDIR")
# machine -> (AUDIT_ARCH, socket, socketpair, (add_key, request_key, keyctl))
ARCHES = {"x86_64": (0xC000003E, 41, 53, (248, 249, 250)), "aarch64": (0xC00000B7, 198, 199, (217, 218, 219))}
IO_URING = (425, 426, 427)
FAMILIES = (2, 10, 16)               # AF_INET, AF_INET6, AF_NETLINK (getaddrinfo asks it for the interfaces)
INSTALL = "sudo apt install bubblewrap"
USERNS = ("; user namespaces may be refused here: on Ubuntu AppArmor lets only programs with a profile make them "
          "(`sudo aa-status | grep bwrap`, `sysctl kernel.apparmor_restrict_unprivileged_userns`)")


def bpf(machine=None, families=FAMILIES):
    """The seccomp filter (classic BPF, `struct sock_filter[]`) for `machine`; RuntimeError when it is not known. `families`: the sockets it
    leaves (`realscreen`: unix ones only)."""
    machine = machine or os.uname().machine
    if machine not in ARCHES:
        raise RuntimeError(f"no socket filter for a {machine} machine")
    arch, sock, pair, keys = ARCHES[machine]
    code, labels = [], {}

    def op(c, k, jt=None, jf=None):
        code.append((c, k, jt, jf))

    def load(off):
        op(0x20, off)                                   # A = the word at `off` of struct seccomp_data

    def eq(k, jt=None, jf=None):
        op(0x15, k, jt, jf)
    load(4)
    eq(arch, None, "kill")                              # a 32-bit program has other call numbers
    load(0)
    op(0x35, 0x40000000, "kill")                        # x32: the same calls by other numbers
    for nr in IO_URING + keys:
        eq(nr, "deny")
    eq(sock, "socket")
    eq(pair, "pair", "allow")
    labels["socket"] = len(code)
    load(16)                                            # args[0], the family: an int, its low word
    for f in families:
        eq(f, "allow")
    op(0x05, 0, "deny")
    # a pair is connected to itself; only a datagram one could still be pointed at another socket
    labels["pair"] = len(code)
    load(16)
    eq(1, None, "deny")
    load(24)
    op(0x54, 0xF)                                       # the type without SOCK_CLOEXEC / SOCK_NONBLOCK
    eq(1, "allow")
    eq(5, "allow", "deny")
    for name, ret in (("allow", 0x7FFF0000), ("deny", 0x00050001), ("kill", 0x80000000)):    # deny: EPERM
        labels[name] = len(code)
        op(0x06, ret)
    out = b""
    for i, (c, k, jt, jf) in enumerate(code):
        def off(name, i=i):
            return 0 if name is None else labels[name] - i - 1
        out += struct.pack("=HBBI", c, 0, 0, off(jt)) if c == 0x05 else struct.pack("=HBBI", c, off(jt), off(jf), k)
    return out


def _real(paths):
    return sorted({os.path.realpath(p) for p in paths})


def _own_home():
    """The user's home by the password database, resolved; None without an entry."""
    import pwd
    try:
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return None


def _dir(path, create, mode=0o777):
    """`path` resolved when it is a folder (made first with `create`), else None."""
    if create and not os.path.lexists(path):
        os.makedirs(path, mode=mode, exist_ok=True)
    return os.path.realpath(path) if os.path.isdir(path) else None


def argv(run, home=None, cwd=None, seccomp=None, create=False):
    """`run` as a bwrap command for the ccbridge home `home`; `seccomp`: the fd the filter is read from. `create`: make
    the folders the limits need (a start does; a trial, `probe`, changes nothing and covers what is there)."""
    from . import reqbg_proc
    users = [u for u in _real(reqbg_proc._users()) if os.path.isdir(u)]
    mine = os.path.realpath(str(home or reqbg_proc.config.home()))
    _dir(mine, create, 0o700)
    homes = [h for h in _real(reqbg_proc.homes(home)) if os.path.isdir(h)]
    out = [BWRAP, "--unshare-user", "--disable-userns", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
           "--unshare-cgroup-try", "--cap-drop", "ALL"]
    if seccomp is not None:
        out += ["--seccomp", str(seccomp)]

    def bind(how, *paths):
        for p in paths:
            if p:
                out.extend([how, p, p])

    def hide(p):
        """Nothing under `p` can be listed, read, written or made."""
        if p and os.path.isdir(p):
            out.extend(["--perms", "0000", "--tmpfs", p, "--remount-ro", p])
        elif p and os.path.exists(p):
            out.extend(["--ro-bind", "/dev/null", p])        # a device on a mount without devices: EACCES
    bind("--ro-bind", "/")
    out += ["--dev", "/dev", "--proc", "/proc"]
    bind("--dev-bind", *sorted(p for g in GPUS for p in glob.glob(g)))
    for d in [d for d in _real(("/run", "/var/run")) if os.path.isdir(d)]:
        out += ["--tmpfs", d]
    dns = os.path.realpath("/etc/resolv.conf")
    if dns.startswith("/run/") and os.path.isfile(dns):
        bind("--ro-bind", dns)
    out += ["--dir", MARK, "--remount-ro", "/run"]
    bind("--bind", *[t for t in _real(TEMP) if os.path.isdir(t)])
    for name in (".X11-unix", ".ICE-unix", f"tmux-{os.getuid()}"):
        p = os.path.join("/tmp", name)
        if not os.path.islink(p):
            hide(p)
    bind("--ro-bind", *users)
    for u in users:
        c = _dir(os.path.join(u, ".cache"), create, 0o700)
        # HOME is the caller's word: a link an earlier run left as its .cache must not open what it points at
        if c and (c.startswith(u + "/") or u == _own_home()):
            bind("--bind", c)
    bind("--ro-bind", *homes)
    # of the homes only this run's own is written; the user's default one (another home given) stays read-only
    bind("--bind", *[_dir(os.path.join(mine, d), create, 0o700) for d in ("scratch", "logs")])
    bind("--ro-bind", _dir(os.path.join(mine, "scratch", "orchestrator"), create, 0o700))
    for d in [os.path.join(h, "term") for h in homes] + [os.path.join(u, ".ssh") for u in users]:
        hide(_dir(d, create, 0o700) or d)
    for h in homes:
        hide(os.path.join(h, reqbg_proc.GATE))
    for k in UNSET:
        out += ["--unsetenv", k]
    tmp = os.environ.get("TMPDIR")
    if tmp and not any(os.path.realpath(tmp) == t or os.path.realpath(tmp).startswith(t + "/") for t in _real(TEMP)):
        out += ["--unsetenv", "TMPDIR"]
    return out + ["--chdir", os.path.realpath(cwd or os.getcwd()), "--"] + list(run)


# bwrap takes over every mount under `/`, one after the other, and ends with exit 1 when one of them goes meanwhile ("Unable to
# apply mount flags ... Invalid argument"): Docker makes and drops a /tmp/containerd-mount<n> for each container. Nothing of
# the run has begun then, so it is started again, this many starts in all (`box.popen` too)
STARTS = 5
START_S = 20.0                       # it stands in about 0.05 s; later than this the caller waits for the run itself
AGAIN = "ccbridge: the sandbox did not stand, nothing had begun: started again\n"
# the last step inside: says on the fd argv[1] that the sandbox stands, waits for the caller's word on argv[2] (none when he was
# interrupted: then nothing runs), and becomes the run, which gets neither fd. argv[3]: "=" and the caller's LC_CTYPE, "" without
# one: Python itself sets it in a C locale. A program without a `#!` line goes to /bin/sh, as with C's execvp (bwrap's own)
_BEGIN = """
import errno, os, signal, sys
say, go, lc, cmd = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4:]
os.environ.pop("LC_CTYPE", None)
if lc: os.environ["LC_CTYPE"] = lc[1:]
try: os.write(say, b"1")
except OSError: pass
if os.read(go, 1) != b"1": sys.exit(1)
os.close(say)
os.close(go)
for s in (signal.SIGPIPE, signal.SIGXFSZ): signal.signal(s, signal.SIG_DFL)
why = None
for p in [cmd[0]] if "/" in cmd[0] else [os.path.join(d, cmd[0]) for d in os.get_exec_path()]:
    try:
        try: os.execv(p, cmd)
        except OSError as e:
            if e.errno != errno.ENOEXEC: raise
            os.execv("/bin/sh", ["/bin/sh", p, *cmd[1:]])
    except (FileNotFoundError, NotADirectoryError) as e: why = why or e
    except OSError as e: why = e if why is None or isinstance(why, (FileNotFoundError, NotADirectoryError)) else why
sys.exit(f"{cmd[0]}: {why}")
"""


def popen(run, home=None, cwd=None, create=True, **kw):
    """`subprocess.Popen` of `run` in the sandbox, once that stands (`STARTS`). RuntimeError / OSError when it cannot start:
    never unconfined. A sandbox that fails each time: its last process, ended, with bwrap's own words."""
    for left in reversed(range(STARTS)):
        p, stands = _start(run, home, cwd, create, kw)
        if stands or not left or p.wait() != 1:              # 1: bwrap's own failure; a stop's signal gives another code
            return p
        for fh in (p.stdin, p.stdout, p.stderr):
            if fh:
                fh.close()
        say_again(kw)


def say_again(kw):
    """`AGAIN` after the failed bwrap's own words, where the caller (`Popen`'s arguments `kw`) keeps them: a file or his own output."""
    to, own = kw.get("stderr"), 2
    if to == subprocess.STDOUT:
        to, own = kw.get("stdout"), 1
    if to in (subprocess.PIPE, subprocess.DEVNULL):
        return
    try:
        os.write(own if to is None else to if isinstance(to, int) else to.fileno(), AGAIN.encode())
    except (OSError, ValueError):                            # a full disk, a closed file: the start itself goes on
        pass


def _start(run, home, cwd, create, kw):
    """One start. -> (the process, False when it ended before the run began)"""
    code, env = bpf(), kw.get("env")
    lc = (os.environ if env is None else env).get("LC_CTYPE")
    fds = [os.memfd_create("ccbridge-seccomp")]
    p = None
    try:
        fds += os.pipe()
        fds += os.pipe()
        fd, stood, say, go, word = fds
        os.write(fd, code)
        os.lseek(fd, 0, os.SEEK_SET)
        begin = [sys.executable, "-I", "-S", "-c", _BEGIN, str(say), str(go), "" if lc is None else "=" + lc]
        p = subprocess.Popen(argv(begin + list(run), home, cwd, fd, create), cwd=cwd, pass_fds=(fd, say, go), **kw)
        fds.remove(say)
        os.close(say)
        stands = not select.select([stood], [], [], START_S)[0] or os.read(stood, 1) != b""
        os.write(word, b"1")                                 # `go` is open here too: never a broken pipe
        return p, stands
    except BaseException:
        if p is not None:                                    # interrupted while it waited: nobody would know the process
            fds.remove(word)
            os.close(word)                                   # no word: the last step inside ends, and the sandbox with it
            try:
                p.wait(5)                                    # not killed at once: a bwrap without its parent can wait for ever
            except subprocess.TimeoutExpired:
                from . import proctree
                proctree.kill_tree(p)
                p.wait()
        raise
    finally:
        for x in fds:
            os.close(x)


# the limits, looked at from inside: prints each one that does not hold (nothing is written, nothing connected)
_LOOK = """
import os, socket, sys
mark, user, *hidden = sys.argv[1:]
bad = []
if not os.path.isdir(mark): bad.append("its marker is missing")
if os.path.exists("/run/docker.sock") or os.path.exists("/run/user"): bad.append("/run is the machine's")
if os.access(user, os.W_OK) or os.access("/run", os.W_OK): bad.append("the home folder is writable")
for p in hidden:
    try:
        os.listdir(p) if os.path.isdir(p) else os.close(os.open(p, os.O_RDONLY))
        bad.append(p + " is readable")
    except FileNotFoundError: pass
    except PermissionError: pass
try:
    socket.socket(socket.AF_UNIX).close()
    bad.append("unix sockets are open")
except PermissionError: pass
print("; ".join(bad) or "ok")
"""


def probe(home=None):
    """A real tiny run in the sandbox that looks whether its limits hold; changes nothing. -> None when they do, else why
    not (for a refusal and for `doctor`)."""
    from . import reqbg_proc
    if not os.access(BWRAP, os.X_OK):
        return f"no {BWRAP}: a REQ background run runs only in its sandbox: {INSTALL}"
    hidden = [os.path.join(h, x) for h in reqbg_proc.homes(home) for x in ("term", reqbg_proc.GATE)]
    hidden += [os.path.join(u, ".ssh") for u in reqbg_proc._users()]
    # looked at before `argv` covers what is there: another run's wrapper may make term/ or the gate right after it, which
    # this trial cannot cover (a start makes them first, `create`). What is there now has to be covered
    hidden = [p for p in hidden if os.path.lexists(p)]
    p = None
    try:
        p = popen([sys.executable, "-I", "-S", "-c", _LOOK, MARK, os.path.expanduser("~")] + hidden, home, "/", False,
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = p.communicate(timeout=20)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        if p is not None:
            p.kill()
            p.communicate()
        return f"the run's sandbox could not be tried: {type(e).__name__}: {e}"
    said = out.decode("utf-8", "replace").strip()
    if p.returncode == 0 and said == "ok":
        return None
    if said:
        return f"the run's sandbox does not hold here: {said}"
    msg = (err.decode("utf-8", "replace").strip().splitlines() or ["?"])[0]
    names = ("namespace", "uid map", "gid map", "uid_map", "Operation not permitted", "Permission denied")
    return f"the run's sandbox does not work here (exit {p.returncode}: {msg})" + (
        USERNS if any(n in msg for n in names) else "")


def marked():
    """True inside a run: `MARK` is there. Only root can make it in the machine's own /run."""
    try:
        return stat.S_ISDIR(os.lstat(MARK).st_mode)
    except OSError:
        return False


def doctor_row():
    """`ccbridge doctor`'s row: (level, detail)."""
    why = probe()
    if why:
        return "WARN", f"their start is refused: {why}"
    return "OK", f"sandboxed by {BWRAP} (a tiny run was tried)"
