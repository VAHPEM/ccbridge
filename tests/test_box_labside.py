# -*- coding: utf-8 -*-
"""The lab side of a `--mast` / `--allow-labhand` job in a box of its own (docs/design/STORE.md, section 3, "The lab"): the worker reaches
it by the relay only. Real boxes, a stand-in for labhand and Mast; the last test asks the real labhand for its tool list, where it is."""
import glob
import json
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest

import box_hides
from box_world import KEY, ask, cfg, no_bwrap, real_box, run, world  # noqa: F401  (world: a fixture)
from ccbridge import box, jobs, labside
from ccbridge.runner import main as runner_main

pytestmark = real_box
SERVER = """#!/usr/bin/python3 -I
import json, os, subprocess, sys
for line in sys.stdin:
    q = json.loads(line)
    if q["do"] == "see":
        r = [p for p in q["paths"] if os.path.exists(p)]
    elif q["do"] == "write":
        r = []
        for p in q["paths"]:
            try:
                open(p, "a").write("lab")
                r.append(p)
            except OSError:
                pass
    elif q["do"] == "run":
        p = subprocess.run(q["argv"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        r = [p.returncode, p.stdout, p.stderr]
    elif q["do"] == "end":
        sys.exit(0)
    else:
        r = {"argv": sys.argv[1:], "env": os.environ.get("LAB_X"), "pid": os.getpid(), "down": os.environ.get("LABHAND_DOWNLOAD_DIR")}
    print(json.dumps(r), flush=True)
"""


@pytest.fixture
def lab(world):  # noqa: F811
    """A user with labhand (its folder, key and program), and a lab job of the world's worktree."""
    w = world
    w.prog = w.file(w.user / "venvs" / "lab" / "bin" / "labhand-mcp", SERVER)
    w.prog.chmod(0o755)
    w.file(w.user / "venvs" / "lab" / "pyvenv.cfg", "")
    w.file(w.user / "labhand" / ".env", KEY)
    w.file(w.user / ".claude" / ".claude.json",
           json.dumps({"mcpServers": {"labhand": {"command": str(w.prog), "args": ["a1"], "env": {"LAB_X": "x1"}}}}))
    w.dir = w.H / "jobs" / "20260101-000000-x"
    w.dir.mkdir(parents=True)
    w.job = jobs.Job(w.dir)
    w.meta = {"id": w.dir.name, "kind": "claude", "status": "starting", "cwd": str(w.wt), "repo": str(w.repo), "allow_labhand": True}
    (w.dir / "meta.json").write_text(json.dumps(w.meta))
    return w


class Side:
    """A lab side that stands, and a worker's box beside it."""

    def __init__(self, w, meta=None):
        self.w, self.meta = w, meta or w.meta
        self.lab = labside.Lab(w.job, self.meta, cfg())

    def __enter__(self):
        self.lab.start(dict(os.environ))
        self.box = box.worker(self.w.job, self.meta, cfg(), None, self.lab)
        return self

    def __exit__(self, *a):
        self.lab.stop()

    def client(self):
        e = labside.relay_entry(self.w.job.id)
        return box.popen(self.box, [e["command"], *e["args"]], "/", stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    @staticmethod
    def say(p, **q):
        p.stdin.write(json.dumps(q) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())


def bye(p):
    p.stdin.close()
    p.wait(30)
    p.stdout.close()


def test_the_worker_talks_to_its_lab_through_the_relay(lab):
    with Side(lab) as s:
        p = s.client()
        got = s.say(p, do="who")
        assert (got["argv"], got["env"], got["down"]) == (["a1"], "x1", str(lab.dir / "downloads"))
        assert len(json.dumps(s.say(p, do="see", paths=["x" * 300000]))) == 2       # more than a pipe holds
        bye(p)
    assert os.listdir(lab.H / "lab") == []


def test_the_worker_sees_nothing_of_the_lab_and_the_lab_nothing_of_the_store(lab, monkeypatch):
    """The worker: the socket and no more. The lab: its own folder and key, no password, no login, no Docker, no git to write."""
    sys_d = lab.tmp / "sys"
    sys_d.mkdir()
    door = socket.socket(socket.AF_UNIX)
    monkeypatch.chdir(sys_d)
    door.bind("libvirt-sock")
    monkeypatch.setattr(box, "HOLDS", {"docker": "/run/docker.sock", "libvirt": str(sys_d / "libvirt-sock")})
    bus = socket.socket(socket.AF_UNIX)
    bus.bind("bus")
    (sys_d / "booted").mkdir()
    monkeypatch.setattr(labside, "BUS", str(sys_d / "bus"))
    monkeypatch.setattr(labside, "BOOTED", str(sys_d / "booted"))
    own = [str(lab.user / "labhand" / ".env"), str(lab.user / ".labhand" / "k"), str(sys_d / "libvirt-sock"),
           labside.BUS, labside.BOOTED]
    hidden = [str(p) for n, p in lab.secrets.items() if n != ".labhand/k"] + ["/run/docker.sock", f"/run/user/{os.getuid()}", str(lab.H / "config.json"),
                                                                             str(lab.other / "a.py")]
    with Side(lab) as s:
        p = s.client()
        assert s.say(p, do="see", paths=own + hidden) == own
        assert ask(s.box, "print(json.dumps([p for p in A[0] if os.path.exists(p)]))", own + hidden) == []
        assert ask(s.box, "print(json.dumps(os.listdir(A[0])))", str(lab.H / "lab")) == [lab.job.id]
        assert ask(s.box, "print(json.dumps(os.listdir(A[0])))", str(lab.H / "lab" / lab.job.id)) == [labside.SOCK]
        may = [str(lab.wt / "from-lab"), str(lab.dir / "downloads" / "f"), str(lab.user / ".mast" / "f"), str(lab.user / ".labhand" / "f")]
        not_ = [str(lab.dotgit / "config"), str(lab.wt / ".git"), str(lab.user / "labhand" / ".env"), str(lab.prog),
                labside.BOOTED + "/f"]
        assert s.say(p, do="write", paths=may + not_) == may
        bye(p)
    door.close()
    bus.close()
    assert (lab.wt / "from-lab").read_text() == "lab"


SHOW = ["systemctl", "show", "-p", "ActiveState", "basic.target"]          # a unit every systemd machine has


def test_systemctl_answers_in_the_lab_and_not_in_the_worker(lab):
    if not (shutil.which("systemctl") and os.path.isdir(labside.BOOTED) and os.path.exists(labside.BUS)):
        pytest.skip(box_hides.why("no systemd with a system bus here"))
    with Side(lab) as s:
        p = s.client()
        got = s.say(p, do="run", argv=SHOW)
        assert got[0] == 0 and got[1].startswith("ActiveState="), got
        bye(p)
        assert ask(s.box, """try:
    socket.socket(socket.AF_UNIX).connect(A[0])
    print(1)
except FileNotFoundError:
    print(0)""", labside.BUS) == 0
        code, out, _ = run(s.box, SHOW)
        assert code and "ActiveState" not in out


def test_without_a_system_bus_the_lab_starts_and_systemctl_says_nothing(lab, monkeypatch):
    monkeypatch.setattr(labside, "BUS", str(lab.tmp / "no-bus"))
    with Side(lab) as s:
        p = s.client()
        assert s.say(p, do="who")["argv"] == ["a1"]
        if shutil.which("systemctl"):
            got = s.say(p, do="run", argv=SHOW)
            assert got[0] and "ActiveState" not in got[1], got
        bye(p)


def test_the_worker_cannot_take_the_socket_away_nor_put_another_there(lab):
    with Side(lab) as s:
        got = ask(s.box, """out = []
for f in (lambda: os.unlink(A[0]), lambda: os.rename(A[0], A[0] + "2"), lambda: open(A[0] + "3", "w")):
    try:
        f(); out.append(1)
    except OSError:
        pass
print(json.dumps(out))""", str(lab.H / "lab" / lab.job.id / labside.SOCK))
        assert got == []


def test_one_session_at_a_time_each_with_a_server_of_its_own(lab):
    with Side(lab) as s:
        a = s.client()
        first = s.say(a, do="who")["pid"]
        b = s.client()
        b.stdin.write('{"do": "who"}\n')
        b.stdin.flush()
        time.sleep(0.5)
        assert jobs.pid_alive(first, fresh=True)
        bye(a)
        second = json.loads(b.stdout.readline())["pid"]
        assert second != first and not jobs.pid_alive(first, fresh=True)
        b.stdin.write('{"do": "end"}\n')                 # the server ends by itself: the worker's end sees it
        b.stdin.flush()
        assert b.wait(30) == 0
        bye(b)


def test_the_lab_ends_whole(lab):
    with Side(lab) as s:
        p = s.client()
        pid, top = s.say(p, do="who")["pid"], s.lab.p.pid
    end = time.time() + 20
    while time.time() < end and (jobs.pid_alive(pid, fresh=True) or jobs.pid_alive(top, fresh=True)):
        time.sleep(0.05)
    assert not jobs.pid_alive(pid, fresh=True) and not jobs.pid_alive(top, fresh=True)
    assert p.wait(30) == 0
    bye(p)
    assert not (lab.H / "lab" / lab.job.id).exists()


def test_no_lab_no_start(lab, monkeypatch):
    lab.prog.unlink()
    with pytest.raises(box.BoxError, match="no such program"):
        Side(lab).__enter__()
    lab.file(lab.user / ".claude" / ".claude.json", "{}")
    with pytest.raises(box.BoxError, match="labhand"):
        Side(lab).__enter__()
    no_bwrap(monkeypatch)
    with pytest.raises(box.BoxError):
        Side(lab).__enter__()
    assert not (lab.H / "lab" / lab.job.id).exists()


def runner(lab, script, **meta):
    """The whole job by the real runner, with a stand-in Claude Code that gets the argv a real one gets."""
    prog = lab.file(lab.user / "venvs" / "claude", "#!/usr/bin/python3 -I\n" + script)
    prog.chmod(0o755)
    (lab.dir / "brief.md").write_text("hello")
    m = dict(lab.meta, claude=str(prog), session_id="s", title="x", **meta)
    (lab.dir / "meta.json").write_text(json.dumps(m))
    old = {s: signal.getsignal(s) for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)}
    try:
        runner_main(str(lab.dir))
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    return jobs.Job(lab.dir)


CLAUDE = """import json, os, subprocess, sys
a = sys.argv
servers = json.loads(a[a.index("--mcp-config") + 1])["mcpServers"]
e = servers["labhand"]
p = subprocess.run([e["command"], *e["args"]], input='{"do": "who"}\\n', capture_output=True, text=True, timeout=60)
json.dump({"servers": servers, "said": p.stdout, "strict": "--strict-mcp-config" in a}, open("got.json", "w"))
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": "ok"}))
"""


def test_a_lab_job_by_the_runner(lab):
    job = runner(lab, CLAUDE)
    assert job.status() == "done", (job.result, (lab.dir / "stderr.log").read_text())
    got = json.loads((lab.wt / "got.json").read_text())
    assert got["strict"] and json.loads(got["said"])["argv"] == ["a1"]
    assert got["servers"]["labhand"] == labside.relay_entry(lab.job.id) and str(lab.prog) not in json.dumps(got["servers"])
    assert os.listdir(lab.H / "lab") == []


def test_a_job_whose_lab_does_not_start_is_not_started(lab):
    lab.prog.unlink()
    job = runner(lab, 'open("ran.txt", "w")\n')
    assert job.status() == "failed" and "lab side did not start" in job.result["error"]
    assert not (lab.wt / "ran.txt").exists()


def test_a_job_without_the_lab_gets_none(lab):
    job = runner(lab, 'import os\nprint(os.listdir(os.environ["CCBRIDGE_HOME"]))\nopen("ran.txt", "w")\n', allow_labhand=False)
    assert (lab.wt / "ran.txt").exists() and not (lab.H / "lab").exists(), job.result


def test_only_a_strict_list_is_started(lab):
    """Without ccbridge's own list Claude Code would read the project's and the user's servers: another way to the lab."""
    conf = json.dumps({"mcpServers": {"labhand": {"command": "direct"}, "beacon": {"command": "b"}, "mast": {"command": "m"}}})
    out = labside.with_relay(["claude", "--strict-mcp-config", "--mcp-config", conf, "-p"], lab.meta, "j")
    assert json.loads(out[3])["mcpServers"] == {"beacon": {"command": "b"}, "labhand": labside.relay_entry("j")} and out[4] == "-p"
    out = labside.with_relay(["claude", "--strict-mcp-config", "--mcp-config", conf], dict(lab.meta, mast={"bin": "m"}), "j")
    assert json.loads(out[3])["mcpServers"] == {"beacon": {"command": "b"}, "mast": labside.relay_entry("j")}
    for bad in (["claude", "--mcp-config", conf], ["claude", "--strict-mcp-config"], ["claude"]):
        with pytest.raises(box.BoxError):
            labside.with_relay(bad, lab.meta, "j")


def test_mast_is_started_only_as_the_plugin_recorded_it(lab):
    """The task's record, never the project's `.mcp.json`: a worker writes that one. Both forms: today's record, and `serve` once the
    plugin's own entry names the relay."""
    r = lab.user / "runs" / "r"
    (r / "mast").mkdir(parents=True)
    good = {"command": str(lab.prog), "args": ["serve", "--config", str(r / "mast" / "policy.toml")], "env": {"LAB_X": "m"}}
    meta = dict(lab.meta, beacon_run=str(r), mast={"bin": str(lab.prog), "policy": "p"}, task="t-1")

    def wired(rec):
        lab.task("t-1", mast_wiring=rec)
        return meta
    parts = [{"keys": ["permissions", "deny"], "value": "x"}, {"keys": ["mcpServers", "mast"], "value": good}]
    assert labside.real_entry(wired({"parts": parts})) == good
    relayed = [{"keys": ["mcpServers", "mast"], "value": labside.relay_entry("j")}]
    assert labside.real_entry(wired({"parts": relayed, "serve": good})) == good
    for bad in ({}, None, {"parts": relayed}, {"serve": dict(good, command="/bin/sh")}, {"serve": dict(good, args=["serve", "--config", "/other"])},
                {"serve": dict(good, args=["-c", "x"])}):
        lab.file(lab.wt / ".mcp.json", json.dumps({"mcpServers": {"mast": good}}))
        with pytest.raises(box.BoxError):
            labside.real_entry(wired(bad))
    with Side(lab, wired({"parts": parts})) as s:
        p = s.client()
        assert s.say(p, do="who")["argv"] == good["args"]
        own = str(r / "mast" / "audit.jsonl")
        s.say(p, do="write", paths=[own, str(r / "x")])
        assert (r / "mast" / "audit.jsonl").read_text() == "lab" and not (r / "x").exists()     # `x` fell into the box's own empty home
        assert ask(s.box, "print(json.dumps(os.listdir(A[0])))", str(r / "mast")) == []      # the worker sees it empty
        bye(p)


def gated(lab, table):
    """(meta, the server's entry) of a Mast job whose policy copy has these `[gate]` keys."""
    r = lab.user / "runs" / "r"
    lab.file(r / "mast" / "policy.toml", 'mode = "envelope"\n\n[gate]\n' + "".join(f"{k} = {json.dumps(str(v))}\n" for k, v in table.items()))
    entry = {"command": str(lab.prog), "args": ["serve", "--config", str(r / "mast" / "policy.toml")], "env": {}}
    lab.task("t-1", mast_wiring={"serve": entry})
    return dict(lab.meta, beacon_run=str(r), mast={"bin": str(lab.prog), "policy": "p"}, task="t-1"), entry


def gate_dirs(lab, stage="aaa", quarantine="bbb"):
    """This task's two folders, a neighbour in each parent."""
    out = {"stage": lab.H / "mast-stage" / stage, "quarantine": lab.H / "lab-quarantine" / quarantine}
    for d in out.values():
        d.mkdir(parents=True, mode=0o700)
        lab.file(d.parent / "neighbour" / "f", "foreign")
    return out


# as labhand's `download_file` puts a file in place
LINK = """import os, sys
d = sys.argv[1]
fd = os.open(d + "/.x.part", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, b"pulled")
os.close(fd)
os.link(d + "/.x.part", d + "/x")
os.unlink(d + "/.x.part")"""


def test_gate_folders_are_written_in_the_lab_box_and_not_in_the_workers(lab):
    d = gate_dirs(lab)
    stage, pulled = d["stage"], d["quarantine"]
    with Side(lab, gated(lab, d)[0]) as s:
        p = s.client()
        assert s.say(p, do="write", paths=[str(stage / "up-1")]) == [str(stage / "up-1")]
        got = s.say(p, do="run", argv=[box.PYTHON, "-I", "-c", LINK, str(pulled)])
        assert got[0] == 0, got
        assert (stage / "up-1").read_text() == "lab" and os.listdir(pulled) == ["x"] and (pulled / "x").read_text() == "pulled"
        for mine in (stage, pulled):
            assert s.say(p, do="run", argv=["ls", "-A", str(mine.parent)])[1].split() == [mine.name]
        bye(p)
        seen = ask(s.box, """out = []
for d in A:
    out += os.listdir(d) if os.path.isdir(d) else []
    try:
        os.makedirs(d, exist_ok=True)
        open(d + "/swapped", "w").write("worker")
    except OSError:
        pass
print(json.dumps(out))""", str(stage), str(pulled), str(stage.parent / "neighbour"), str(pulled.parent / "neighbour"))
        assert seen == []
    assert os.listdir(stage) == ["up-1"] and os.listdir(pulled) == ["x"] and not list(lab.H.glob("*/neighbour/swapped"))


def test_gate_folders_of_a_repo_test(lab):
    """`<task>/stage` alone, no quarantine; the gate makes its private git dir beside it, in the box's own memory."""
    stage = gate_dirs(lab, "t-1/stage")["stage"]
    lab.file(stage.parent / "host-only", "x")
    with Side(lab, gated(lab, {"stage": stage})[0]) as s:
        p = s.client()
        made = stage.parent / "repo-test.git"
        assert s.say(p, do="run", argv=["mkdir", str(made)])[0] == 0
        assert s.say(p, do="write", paths=[str(stage / "a.tar"), str(made / "config")]) == [str(stage / "a.tar"), str(made / "config")]
        assert s.say(p, do="see", paths=[str(stage.parent / "host-only"), str(lab.H / "lab-quarantine")]) == []
        bye(p)
    assert (stage / "a.tar").read_text() == "lab" and not made.exists()


def test_gate_folders_elsewhere_are_refused(lab):
    d = gate_dirs(lab)
    stage, top = d["stage"], d["stage"].parent
    (top / "link").symlink_to(top / "neighbour")
    (top / "out").symlink_to(lab.user / ".ssh")
    (stage / "in").mkdir()
    (top / "via").symlink_to(stage)
    for p in (lab.user / ".ssh", lab.wt, lab.H, top, f"{top}/", d["quarantine"], top / "link", top / "out", top / "via" / "in",
              f"{stage}/../neighbour", f"{top}/../store", f"{top}-2", "mast-stage/aaa", top / "missing", top / "neighbour" / "f"):
        meta, entry = gated(lab, dict(d, stage=p))
        with pytest.raises(box.BoxError) as e:
            labside.lab_box(lab.job, meta, cfg(), entry)
        assert f"stage folder {str(p)!r}" in str(e.value), p
    meta, entry = gated(lab, dict(d, quarantine=stage))
    with pytest.raises(box.BoxError, match="quarantine folder"):
        labside.lab_box(lab.job, meta, cfg(), entry)
    copy = lab.user / "runs" / "r" / "mast" / "policy.toml"
    for text in ("[gate]\nstage = 7\n", '[gate]\nstage = "\\u0000"\n', "[gate\n"):
        copy.write_text(text)
        with pytest.raises(box.BoxError, match="gate's .*folder"):
            labside.lab_box(lab.job, meta, cfg(), entry)


def test_gate_folders_below_a_linked_parent_are_refused(lab):
    real = lab.user / "elsewhere"
    (real / "aaa").mkdir(parents=True)
    (lab.H / "mast-stage").symlink_to(real)
    for p in (lab.H / "mast-stage" / "aaa", real / "aaa"):
        meta, entry = gated(lab, {"stage": p})
        with pytest.raises(box.BoxError, match="stage folder"):
            labside.lab_box(lab.job, meta, cfg(), entry)


def test_a_link_in_place_of_the_mast_folder_is_refused(lab):
    r = lab.user / "runs" / "r"
    r.mkdir(parents=True)
    (r / "mast").symlink_to(lab.user / ".ssh")
    good = {"command": str(lab.prog), "args": ["serve", "--config", str(r / "mast" / "policy.toml")]}
    with pytest.raises(box.BoxError, match="link"):
        labside.lab_box(lab.job, dict(lab.meta, beacon_run=str(r), mast={"bin": str(lab.prog)}), cfg(), good)


def test_the_whole_home_is_never_a_tool(lab, monkeypatch):
    monkeypatch.setenv("LABHAND_DIR", str(lab.user))
    with pytest.raises(box.BoxError, match="whole home"):
        labside.lab_tools(cfg(), {"command": str(lab.prog)})


def test_an_editable_checkout_is_found(lab):
    d = lab.user / "venvs" / "lab" / "lib" / "python3.14" / "site-packages" / "labhand-1.dist-info"
    lab.file(d / "direct_url.json", json.dumps({"url": f"file://{lab.user}/src%20x/labhand", "dir_info": {"editable": True}}))
    lab.file(d.parent / "o.dist-info" / "direct_url.json", json.dumps({"url": "file:///elsewhere", "dir_info": {}}))
    assert labside.checkouts(str(lab.user / "venvs" / "lab")) == [f"{lab.user}/src x/labhand"]


def test_a_relay_without_a_lab_says_so(tmp_path):
    p = subprocess.run([sys.executable, "-I", "-S", labside.RELAY, str(tmp_path / "mcp.sock")], capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 1 and "no lab side" in p.stderr


LIST = """import asyncio, json
from labhand import mcp_server
print(json.dumps([[t.name, sorted((getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}).get("properties", {}))]
                  for t in asyncio.run(mcp_server.mcp.list_tools())]))"""


def test_no_tool_of_the_real_labhand_takes_a_vm_definition():
    """libvirt's socket is as good as root: only labhand's own calls stand before it. No tool that works on a VM takes more than a host, a
    name, a way and a time: no XML, no path, no `virsh` arguments. Only the list is asked for; no lab machine is contacted."""
    found = glob.glob(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, "venvs", "*", "bin", "labhand-mcp"))      # the suite has a HOME of its own
    p = subprocess.run([os.path.join(os.path.dirname(found[0]), "python"), "-I", "-c", LIST], capture_output=True, text=True,
                       timeout=60) if found else None
    if not p or p.returncode:
        pytest.skip(box_hides.why("no labhand here that lists its tools"))
    tools = dict(json.loads(p.stdout))
    vm = {n: a for n, a in tools.items() if n.startswith("vm_")}
    assert vm and set().union(*vm.values()) <= {"host", "name", "action", "how", "disposable", "timeout"}, vm
    assert not [n for n in tools if "virsh" in n or "libvirt" in n or "define" in n]
    assert not [(n, a) for n, args in tools.items() for a in args if a in ("xml", "definition", "domain", "virsh", "uri")]
