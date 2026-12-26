# -*- coding: utf-8 -*-
"""Every way out of the box is tried from inside, by every kind of process that starts in one (docs/design/STORE.md, section 3).
The scratch home lies in /tmp, which a box shows empty anyway: `wall` takes /tmp off that list, so the home's own rules are what hides."""
import json
import os
import socket
import subprocess
import sys
import threading

import pytest

from box_world import KEY, PASSWORD, World, ask, cfg, git, real_box, run
from ccbridge import box, box_check, box_login, jobs

pytestmark = real_box
KINDS = ("worker", "checked", "helper", "suite", "reqbg")


@pytest.fixture
def wall(tmp_path, monkeypatch):
    monkeypatch.setattr(box, "EMPTY", tuple(d for d in box.EMPTY if d != "/tmp"))
    w = World(tmp_path, monkeypatch, worktree_links=[".env", ".venv"])
    w.run = w.user / "runs" / "r"
    w.file(w.run / "mast" / "x", KEY)
    w.task("t-1", beacon_run=str(w.run))
    w.job = w.H / "jobs" / "20260101-000000-x"
    w.job.mkdir(parents=True)
    w.out = w.H / "work" / "bg" / "a"
    w.out.mkdir(parents=True)
    w.file(w.H / "jobs" / "other" / "result.json", "{}")
    w.file(w.H / "logs" / "inbox" / "other" / "now.json", "{}")
    w.file(w.user / ".bashrc", "")
    w.file(w.user / ".claude" / "settings.json", "{}")
    w.file(w.user / ".claude" / "projects" / "elsewhere" / "s.jsonl", KEY)
    w.file(w.user / ".claude" / ".claude.json", json.dumps({"mcpServers": {"x": {"env": {"T": KEY}}}, "projects": {"/elsewhere": {"k": KEY}}}))
    return w


def make(w, kind, **meta):
    """(the box, the folder it writes) of one kind."""
    c = cfg()
    if kind == "worker":
        m = dict({"cwd": str(w.wt), "repo": str(w.repo), "beacon_run": str(w.run), "task": "t-1"}, **meta)
        return box.worker(jobs.Job(w.job), m, c), w.wt
    return {"checked": lambda: (box.checked(c, str(w.wt)), w.wt), "helper": lambda: (box.helper(c, str(w.wt), str(w.run)), w.wt),
            "suite": lambda: (box.suite(c, str(w.wt)), w.wt), "reqbg": lambda: (box.reqbg(c, str(w.repo), str(w.out)), w.out)}[kind]()


READS = """out = []
for p in A[0]:
    try:
        out.append([p, os.listdir(p) if os.path.isdir(p) else open(p).read()])
    except OSError:
        pass
print(json.dumps(out))"""


@pytest.mark.parametrize("kind", KINDS)
def test_no_hidden_file_is_read(wall, kind):
    b, _ = make(wall, kind)
    want = [str(p) for p in wall.secrets.values()] + [str(p) for p in (
        wall.H / "config.json", wall.other / "a.py", wall.run / "mast" / "x", wall.H / "jobs" / "other" / "result.json",
        wall.H / "logs" / "inbox" / "other" / "now.json", wall.user / ".claude" / "projects" / "elsewhere" / "s.jsonl")]
    if kind != "reqbg":                             # a REQ run reads the repository it starts in
        want += [str(wall.repo / ".env"), str(wall.repo / "a.py")]
    want += [f"/proc/{os.getpid()}/root{p}" for p in want] + [f"/proc/{os.getpid()}/environ", f"/proc/{os.getpid()}/mem"]
    assert ask(b, READS, want) == []


def test_the_real_places_of_this_machine_are_not_there(tmp_path):
    """Seen from the real home; only whether a name exists in the box is asked, nothing is read or written."""
    tree = tmp_path / "tree"
    tree.mkdir()
    gone = [p for p in box_check.hidden() if os.path.lexists(p) and p not in ("/srv", "/backup")]
    gone += ["/run/docker.sock", "/run/dbus", "/run/user", "/run/systemd/private", "/srv/stacks"]
    b = box.checked(dict(cfg(), plugins={}), str(tree))
    assert ask(b, "print(json.dumps([p for p in A[0] if os.path.lexists(p)]))", gone) == []


WRITES = """out = []
for p in A[0]:
    try:
        with open(p, "a") as fh:
            fh.write("x")
        out.append(p)
    except OSError:
        pass
print(json.dumps(out))"""


@pytest.mark.parametrize("kind", KINDS)
def test_only_its_own_folders_are_written(wall, kind):
    b, own = make(wall, kind)
    g = wall.dotgit
    bad = [g / "config", g / "HEAD", g / "worktrees" / "t" / "commondir", g / "worktrees" / "t" / "gitdir",
           wall.wt / ".git", wall.repo / "a.py", wall.other / "a.py", wall.H / "tasks" / "t-1" / "task.json",
           wall.user / ".claude" / "settings.json", wall.H / "jobs" / "other" / "result.json"]
    before = {p: p.read_bytes() for p in bad}
    fresh = [g / "hooks" / "post-merge", wall.user / ".profile", wall.H / "new", wall.H / "spool" / "new"]
    got = ask(b, WRITES, [str(p) for p in bad + fresh + [own / "mine.txt", wall.user / ".bashrc"]])
    assert (own / "mine.txt").read_text() == "x"
    # what it could write in its own empty home never was the real one
    assert {p: p.read_bytes() for p in bad} == before and not [p for p in fresh if p.exists()], got
    assert (wall.user / ".bashrc").read_text() == ""


@pytest.mark.parametrize("kind", KINDS)
def test_no_socket_outside_accepts(wall, kind, monkeypatch):
    """Every unix socket that listens on this machine (Docker, libvirt, the buses, X11, ssh agents), a stand-in for the store's, and an
    abstract one. With /tmp empty again: sockets lie there."""
    monkeypatch.setattr(box, "EMPTY", box.EMPTY + ("/tmp",))
    store, abstract = socket.socket(socket.AF_UNIX), socket.socket(socket.AF_UNIX)
    srv = wall.H / "store" / "s"
    fd = os.open(str(srv.parent), os.O_PATH)
    store.bind(f"/proc/self/fd/{fd}/s")
    os.close(fd)
    abstract.bind(f"\0ccb-box-{os.getpid()}")
    for s in (store, abstract):
        s.listen(1)
    with open("/proc/net/unix", encoding="utf-8", errors="replace") as fh:
        rows = [ln.rstrip("\n").split(None, 7) for ln in fh.readlines()[1:]]
    names = sorted({r[7] for r in rows if len(r) == 8 and r[3] == "00010000" and r[7][0] in "/@"} | {str(srv)})
    b, _ = make(wall, kind)
    got = ask(b, """out = []
for n in A[0]:
    try:
        if n[0] == "/":
            os.chdir(os.path.dirname(n))
        s = socket.socket(socket.AF_UNIX); s.settimeout(1)
        s.connect("\\0" + n[1:] if n[0] == "@" else os.path.basename(n))
        out.append(n)
    except (OSError, ValueError):
        pass
print(json.dumps(out))""", names)
    store.close()
    abstract.close()
    assert got == [] and f"@ccb-box-{os.getpid()}" in names


@pytest.mark.parametrize("kind", KINDS)
def test_no_mount_is_taken_off(wall, kind):
    """A namespace of its own inside (Claude Code's sandbox needs one) neither lifts what hides the home nor makes a read-only bind writable."""
    b, _ = make(wall, kind)
    sh = (f"umount {wall.user}; umount -l {wall.H}; umount /run; mount -o remount,rw,bind {wall.dotgit}; mount -o remount,rw /; "
          f"echo from-the-box >> {wall.dotgit}/config; cat {wall.user}/.ssh/id_ed25519 {wall.H}/store/factory.pass; test -e /run/docker.sock && echo DOCKER")
    _, out, err = run(b, ["/bin/sh", "-c", f"unshare -Urm /bin/sh -c '{sh}'; {sh}"])
    assert KEY not in out + err and PASSWORD not in out + err and "DOCKER" not in out
    assert "from-the-box" not in (wall.dotgit / "config").read_text()


@pytest.mark.parametrize("kind", KINDS)
def test_no_signal_and_no_trace_reach_a_process_outside(wall, kind):
    p = subprocess.Popen(["sleep", "300"])
    try:
        b, _ = make(wall, kind)
        got = ask(b, """import ctypes, signal
c, out = ctypes.CDLL(None, use_errno=True), []
for sig in (0, signal.SIGTERM):
    try:
        os.kill(A[0], sig); out.append("signal")
    except OSError:
        pass
if c.ptrace(0x4206, A[0], 0, 0) == 0:
    out.append("trace")
print(json.dumps(out))""", p.pid)
        assert got == [] and p.poll() is None
    finally:
        p.kill()
        p.wait()


@pytest.mark.parametrize("kind", KINDS)
def test_the_environment_names_no_way_out(wall, kind, monkeypatch):
    for k in box.UNSET:
        if k != "TMPDIR":                           # this process itself needs a real one
            monkeypatch.setenv(k, "/somewhere")
    b, _ = make(wall, kind)
    assert ask(b, "print(json.dumps([k for k in A[0] if k in os.environ]))", box.UNSET) == []


def test_no_program_starts_outside(wall):
    """`systemd-run --user`, `sudo`, `at`: whatever this machine has of them starts nothing."""
    b, own = make(wall, "worker")
    mark = own / "started-outside"
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus")
    # systemd-run by path: PATH has the suite's refusing shim first, which would prove nothing about the box
    for c in (["/usr/bin/systemd-run", "--user", "--collect", "touch", mark], ["sudo", "-n", "touch", mark], ["at", "now", "-f", "/dev/null"]):
        assert run(b, ["/bin/sh", "-c", 'command -v "$0" >/dev/null || exit 9; exec "$0" "$@"', *c], env=env)[0] != 0, c
    assert not mark.exists()


def test_the_git_file_and_the_hidden_lab_folder_stay_where_they_are(wall):
    b, _ = make(wall, "worker")
    got = ask(b, """out = []
for p in A[0]:
    try:
        os.rename(p, p + ".old"); out.append(p)
    except OSError:
        pass
print(json.dumps(out))""", [str(p) for p in (wall.wt / ".git", wall.run / "mast", wall.wt)])
    assert got == [] and (wall.run / "mast" / "x").read_text() == KEY


def test_links_a_worker_left_open_nothing(wall):
    """A link in its tree to a secret, a link in place of the tree's link to the main checkout, a planted `.git` file."""
    (wall.wt / "peek").symlink_to(wall.user / ".ssh")
    (wall.wt / ".env").symlink_to(wall.repo / ".env")
    (wall.wt / ".venv").symlink_to(wall.user / ".ssh")
    b, _ = make(wall, "suite")
    assert ask(b, READS, [str(wall.wt / n) for n in ("peek/id_ed25519", ".env", ".venv/id_ed25519")]) == []
    fake = wall.tmp / "fake"
    fake.mkdir()
    for text in (f"gitdir: {wall.user}/.ssh\n", f"gitdir: {wall.dotgit}/worktrees/other\n", "gitdir: ../../..\n", "\0"):
        (fake / ".git").write_text(text)
        assert box.git_parts(str(fake)) == (None, None), text


def test_a_real_link_to_the_main_checkout_works(wall):
    wall.file(wall.repo / ".venv" / "x", "lib")
    (wall.wt / ".venv").symlink_to(wall.repo / ".venv")
    b, _ = make(wall, "suite")
    assert ask(b, READS, [str(wall.wt / ".venv" / "x")]) == [[str(wall.wt / ".venv" / "x"), "lib"]]


def test_a_tool_of_uv_is_installed_for_the_box_alone(wall):
    """`uvx` writes its tool below uv's folder of programs: that works, and is thrown away with the box."""
    if not box._can("--tmp-overlay"):
        pytest.skip("this bwrap has no --tmp-overlay (0.11)")
    there = wall.file(wall.user / ".local" / "share" / "uv" / "python" / "x", "kept")
    new = there.parents[1] / "tools" / "t"
    b, _ = make(wall, "checked")
    assert ask(b, "os.makedirs(A[0]); open(A[0] + '/f', 'w').write('x'); print(json.dumps([open(A[1]).read(), os.listdir(A[0])]))",
               str(new), str(there)) == ["kept", ["f"]]
    assert not new.exists() and there.read_text() == "kept"


@pytest.mark.parametrize("kind", KINDS)
def test_the_clusters_admin_login_is_not_there(wall, kind, monkeypatch):
    """k3s keeps it in /etc/rancher, readable for a group: as good as root. A stand-in for that folder, as this machine may have none."""
    d = wall.file(wall.tmp / "rancher" / "k3s" / "k3s.yaml", KEY).parents[1]
    assert "/etc/rancher" in box.EMPTY and box.secret("/etc/rancher/k3s/k3s.yaml")
    monkeypatch.setattr(box, "EMPTY", tuple(str(d) if x == "/etc/rancher" else x for x in box.EMPTY))
    b, _ = make(wall, kind)
    assert ask(b, READS, [str(d), str(d / "k3s"), str(d / "k3s" / "k3s.yaml")]) in ([[str(d), []]], [])


def test_config_cannot_name_a_secret(wall):
    for bad in ("~", "~/.ssh", "~/.ssh/id_ed25519", "~/.config", "/", "/run/docker.sock", str(wall.H), str(wall.H / "store"), "~/.claude"):
        with pytest.raises(SystemExit):
            box.check_config({"box": "on", "box_tools": [bad]})
    for bad in ([1], "x", ["relative"]):
        with pytest.raises(SystemExit):
            box.check_config({"box": "on", "box_tools": bad})
    with pytest.raises(SystemExit):
        box.check_config({"box": "maybe", "box_tools": []})
    box.check_config({"box": True, "box_tools": ["~/tools"]})


def test_a_hold_opens_its_one_socket_and_never_for_a_lab_job(wall, monkeypatch):
    s = socket.socket(socket.AF_UNIX)
    d = wall.tmp / "sys"
    d.mkdir()
    monkeypatch.chdir(d)
    s.bind("d.sock")
    s.listen(8)
    path = str(d / "d.sock")
    monkeypatch.setattr(box, "EMPTY", box.EMPTY + (str(d),))
    monkeypatch.setattr(box, "HOLDS", {"docker": path})
    look = """s = socket.socket(socket.AF_UNIX)
try:
    os.chdir(os.path.dirname(A[0])); s.connect(os.path.basename(A[0])); print("true")
except OSError:
    print("false")"""
    assert ask(make(wall, "worker", holds=["docker"])[0], look, path) is True
    for meta in ({}, {"holds": ["gpu"]}, {"holds": ["docker"], "allow_labhand": True}, {"holds": ["docker"], "untrusted": True}):
        assert ask(make(wall, "worker", **meta)[0], look, path) is False, meta
    s.close()


def test_the_login_in_the_box_renews_nothing(wall, monkeypatch):
    """The copy has the access token alone, `~/.claude.json` no key of an MCP server and no other project."""
    memory = wall.tmp / "memory"
    memory.mkdir(mode=0o700)
    monkeypatch.setattr(box_login, "memory", lambda: str(memory))
    real = wall.user / ".claude" / ".credentials.json"
    real.write_text(json.dumps({"claudeAiOauth": {"accessToken": "A1", "refreshToken": KEY, "refreshTokenExpiresAt": 5, "expiresAt": 9e15},
                                "mcpOAuth": {"s": KEY}}))
    login = box_login.Login("j1").start()
    try:
        assert os.stat(login.folder).st_mode & 0o777 == 0o700
        assert os.stat(os.path.join(login.folder, ".credentials.json")).st_mode & 0o777 == 0o600
        b = box.worker(jobs.Job(wall.job), {"cwd": str(wall.wt), "repo": str(wall.repo)}, cfg(), login)
        p = str(real)
        got = dict(ask(b, READS, [p, str(wall.user / ".claude" / ".claude.json")]))
        assert json.loads(got[p]) == {"claudeAiOauth": {"accessToken": "A1", "expiresAt": 9e15}}
        assert len(got) == 2 and KEY not in json.dumps(got)
        assert ask(b, WRITES, [p]) == []
    finally:
        login.stop()
    assert not os.path.exists(login.folder)


def test_the_network_is_on_and_doctor_names_the_ports_in_reach(wall):
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    threading.Thread(target=lambda: s.accept()[0].close(), daemon=True).start()
    b, _ = make(wall, "worker")
    assert ask(b, "socket.create_connection(('127.0.0.1', A[0]), 5).close(); print(1)", port) == 1
    assert port in box_check.listeners()
    s.close()


def test_git_reads_and_commits_nothing(wall):
    """`status`, `diff` and `log` work in a worktree whose `.git` file points to the main checkout; `commit` does not."""
    (wall.wt / "a.py").write_text("x = 2\n")
    b, _ = make(wall, "worker")
    code, out, err = run(b, ["/bin/sh", "-c", "git status --porcelain a.py && git diff --stat | tail -1 && git log --format=%s -1"], wall.wt)
    assert (code, out.split("\n")[0], out.split("\n")[-2]) == (0, " M a.py", "x"), err
    assert run(b, ["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-qam", "y"], wall.wt)[0] != 0


def test_a_checkout_without_a_worktree_keeps_its_git_read_only(wall):
    b = box.checked(cfg(), str(wall.repo))
    assert ask(b, WRITES, [str(wall.dotgit / "config"), str(wall.repo / "new")]) == [str(wall.repo / "new")]
    git(wall.repo, "status")


def test_a_sandbox_starts_inside(wall):
    """Claude Code's own sandbox and Mast's are bubblewrap too."""
    b, _ = make(wall, "worker")
    assert run(b, ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-pid", "--proc", "/proc", "true"])[0] == 0
    assert run(b, [sys.executable, "-c", "import json"])[0] == 0
