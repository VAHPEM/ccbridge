# -*- coding: utf-8 -*-
"""Stop all's launch log (plan stopall-1211 T3, REQ-46 arm `tag_launchlog`): a PreToolUse Bash hook in every pane and
worker records the labels of `launchctl submit` / `bootstrap` / `load`; Stop all stops a launchd job only when its
label is in that record and still loaded. A job only under a ccbridge path is listed "not by record", never touched.
Hermetic: the fake OS layer of test_stopall_bg (no real ps, kill or launchctl); the hook script runs for real on
temp files only."""
import json
import os
import shlex
import stat
import subprocess
import sys
import time

import ownclock
from ccbridge import cli, launchlog, stopall, stopall_bg as bg, termlaunch, worker_sandbox
from test_stopall import env  # noqa: F401  (the fixture)
from test_stopall_bg import PRINT, _real_parts_nothing_else, fos  # noqa: F401  (the fixture)

SCRIPT = os.path.join(os.path.dirname(launchlog.__file__), "launchlog.py")
REQ43 = "com.vahpem.req43-pipeline"
VE = "com.vahpem.ve-own"            # Ve's own job of the same shape (program under ~/.ccbridge), never recorded


def _lc(record, labels):
    """A fake `launchctl` (never the real one) listing `labels` as loaded; -> the env the hook runs with."""
    d = os.path.dirname(str(record)) or "."
    os.makedirs(d, exist_ok=True)
    lst, exe = os.path.join(d, "lc.list"), os.path.join(d, "lc.sh")
    with open(lst, "w") as fh:
        fh.write("PID\tStatus\tLabel\n" + "".join(f"-\t0\t{x}\n" for x in labels))
    with open(exe, "w") as fh:
        fh.write(f"#!/bin/sh\n[ \"$1\" = list ] && exec cat {shlex.quote(lst)}\nexit 9\n")
    os.chmod(exe, 0o700)
    return dict(os.environ, CCBRIDGE_LAUNCHLOG_LAUNCHCTL=exe)


def _hook_call(record, command, raw=None, who=("job",), cwd="/tmp", event="PreToolUse", tid="tu1"):
    """(argv, stdin) of one hook call."""
    data = raw if raw is not None else json.dumps({"session_id": "s1", "cwd": cwd, "hook_event_name": event,
                                                   "tool_use_id": tid, "tool_name": "Bash",
                                                   "tool_input": {"command": command}})
    return [sys.executable, "-I", SCRIPT, str(record), *who], data.encode()


def _hook(record, command, *, loaded=(), **kw):
    argv, data = _hook_call(record, command, **kw)
    return subprocess.run(argv, input=data, capture_output=True, timeout=30, env=_lc(record, loaded))


def _call(record, command, before=(), after=(), post="PostToolUse", **kw):
    """One Bash call: Pre with `before` loaded, then its Post hook with `after` loaded -> both results."""
    return _hook(record, command, loaded=before, **kw), _hook(record, command, loaded=after, event=post, **kw)


def _plist(path, label):
    import plistlib
    with open(path, "wb") as fh:
        plistlib.dump({"Label": label, "ProgramArguments": ["/bin/true"]}, fh)
    return str(path)


# --- the hook ------------------------------------------------------------------------------------------------------
def test_stopall_launchlog_hook_parses_three_forms(tmp_path):
    p = _plist(tmp_path / "boot.plist", "com.x.boot")
    q = _plist(tmp_path / "load.plist", "com.x.load")
    got = launchlog.parse(f"cd {tmp_path} && launchctl bootstrap gui/501 boot.plist; /bin/launchctl load -w '{q}'")
    assert [(x["how"], x["label"], x["plist"]) for x in got] == [("bootstrap", "com.x.boot", p),
                                                                 ("load", "com.x.load", q)]
    for dom in ("gui/$(id -u)", 'gui/"$(id -u)"', "gui/$UID", "gui/`id -u`"):      # F2: one word, plist kept
        got = launchlog.parse(f"launchctl bootstrap {dom} {p}", "/w")
        assert [(x["label"], x["plist"]) for x in got] == [("com.x.boot", p)], dom
    for tail in ("2>/dev/null", "> log.txt 2>&1", "&>/dev/null", "</dev/null >>o.log"):   # F3: no redirect word
        got = launchlog.parse(f"launchctl bootstrap gui/501 {p} {tail}", str(tmp_path))
        assert [x["plist"] for x in got] == [p], tail
    got = launchlog.parse(f"launchctl submit -l {REQ43} -o /tmp/o.log -- /bin/zsh -c 'cd ~/r && python train_lm.py'")
    assert [(x["how"], x["label"]) for x in got] == [("submit", REQ43)]


def test_stopall_launchlog_hook_parses_sh_c_chains_and_quotes():
    cases = {
        "sh -c 'launchctl submit -l a.b -- /bin/sleep 9' && echo ok": ["a.b"],
        'bash -lc "env X=1 nohup launchctl submit -l \\"q r\\" -- y"': ["q r"],
        "true && launchctl submit -l one -- x || launchctl submit -l two -- y": ["one", "two"],
        "launchctl submit -l n1 -- a\nlaunchctl submit -l n2 -- b": ["n1", "n2"],
        "v=$(launchctl submit -l sub -- y) | cat": ["sub"],
        "echo launchctl submit -l no; launchctl list; launchctl remove x": [],
        "launchctl submit -p /bin/x -- -l notalabel": [],
        "x=`launchctl submit -l bq -- y`; echo '$(launchctl submit -l no -- z)'": ["bq"],
        "echo 'open quote": [],
    }
    for cmd, want in cases.items():
        assert [x["label"] for x in launchlog.parse(cmd, "/tmp")] == want, cmd


def test_stopall_launchlog_hook_plist_written_later_resolves_at_find(tmp_path):
    p = tmp_path / "later.plist"
    got = launchlog.parse(f"cat > {p} <<EOF\nx\nEOF\nlaunchctl bootstrap gui/501 {p}")
    assert got == [{"how": "bootstrap", "label": None, "plist": str(p)}]      # not there yet: the path is kept
    _plist(p, "com.x.later")
    assert launchlog.recorded(got)[0] == {"com.x.later"}


def test_stopall_launchlog_hook_always_allows_and_records_0600(tmp_path):
    rec = tmp_path / "home" / "launchlog.jsonl"
    for r in _call(rec, f"launchctl submit -l {REQ43} -- /bin/zsh run.sh", after=[REQ43], cwd="/w"):
        assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")             # no decision: the command runs as is
    assert stat.S_IMODE(os.stat(rec).st_mode) == 0o600
    e = launchlog.read(str(rec))
    assert [(x["label"], x["how"], x["who"], x["session"], x["cwd"]) for x in e] == [(REQ43, "submit", "job", "s1",
                                                                                     "/w")]
    os.chmod(rec, 0o644)
    _call(rec, "launchctl submit -l two -- x", after=["two"], tid="tu2")
    assert stat.S_IMODE(os.stat(rec).st_mode) == 0o600 and len(launchlog.read(str(rec))) == 2
    for raw in ("not json launchctl", "", json.dumps({"tool_input": {"command": 5}}) + " launchctl"):
        r = _hook(rec, None, raw=raw)
        assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    bad = tmp_path / "adir"
    bad.mkdir()                                                                 # the record cannot be written
    for r in _call(bad, "launchctl submit -l x -- y", after=["x"]):
        assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")
    r = _hook(rec, "ls -la")                                                    # no launchctl: nothing written
    assert r.returncode == 0 and len(launchlog.read(str(rec))) == 2
    assert os.listdir(str(rec) + launchlog.PENDING) == []                      # each Post took its pending file


def test_stopall_launchlog_hook_fast(tmp_path):
    rec = tmp_path / "launchlog.jsonl"
    best = min(_timed(rec) for _ in range(5))
    assert best < 0.5, best                    # measured ~30 ms


def _timed(rec):
    """The hook's own time, its waits too: the wall clock also counts the machine's load, CPU time misses a sleep or a lock."""
    took, code, out = ownclock.child(*_hook_call(rec, "launchctl submit -l f -- /bin/true"), env=_lc(rec, ()))
    assert (code, out) == (0, b"")
    return took


def test_stopall_launchlog_hook_in_panes_and_workers_beside_logfilter(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "h"))
    hk = termlaunch.hooks()
    for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        pre = [e for e in hk[event] if e.get("matcher") == "Bash"]
        assert len(pre) == 1 and "launchlog.py" in pre[0]["hooks"][0]["command"], event
        assert " -I " in pre[0]["hooks"][0]["command"] and termlaunch.DIR_SLOT in pre[0]["hooks"][0]["command"]
    pane = tmp_path / "pane dir"
    cmd = pre[0]["hooks"][0]["command"].replace(termlaunch.DIR_SLOT, shlex.quote(str(pane)))
    for event, loaded in (("PreToolUse", []), ("PostToolUse", ["pp"])):
        d = {"hook_event_name": event, "tool_use_id": "t", "tool_input": {"command": "launchctl submit -l pp -- x"}}
        r = subprocess.run(cmd, shell=True, input=json.dumps(d), text=True, capture_output=True, timeout=30,
                           env=_lc(tmp_path / "lc" / "x", loaded))
        assert (r.returncode, r.stdout) == (0, "")
    e = launchlog.read(str(tmp_path / "h" / launchlog.NAME))
    assert [(x["label"], x["who"], x["pane"]) for x in e] == [("pp", "pane", str(pane))]
    ws = json.loads(worker_sandbox.worker_settings(False))["hooks"]
    alone = ws["PreToolUse"]
    assert len(alone) == 1 and "launchlog.py" in alone[0]["hooks"][0]["command"] and alone[0]["matcher"] == "Bash"
    assert all(ws[ev][0]["hooks"][0]["command"] == alone[0]["hooks"][0]["command"] and ws[ev][0]["matcher"] == "Bash"
               for ev in ("PostToolUse", "PostToolUseFailure"))
    both = json.loads(worker_sandbox.worker_settings(False, bash_hook="LOGFILTER"))["hooks"]["PreToolUse"]
    assert [h["hooks"][0]["command"] for h in both][0] == "LOGFILTER"           # logfilter's runs, and ours too
    assert "launchlog.py" in both[1]["hooks"][0]["command"] and both[1]["matcher"] == "Bash"
    deny = json.loads(worker_sandbox.worker_settings(False))["permissions"]["deny"]
    assert any(d.startswith("Write(") and d.endswith("launchlog.jsonl)") for d in deny)   # a worker cannot forge it
    assert "Bash(*launchlog.jsonl*)" in deny                                     # best effort on the command text


def test_stopall_launchlog_hook_records_only_newly_loaded(fos, tmp_path):
    """F1: a launchctl that never ran (`false && ...`), was denied (no Post hook), or failed on a job already loaded
    records nothing; Ve's own agent then is never stopped. A job the call newly loaded is recorded."""
    ve = "com.ve.own-agent"
    p = _plist(tmp_path / f"{ve}.plist", ve)
    fos.labels[ve] = f"x = {{\n\tpath = {p}\n\tprogram = /usr/local/bin/ve-tool\n\tpid = 77\n}}\n"
    rec = os.path.join(fos.home, launchlog.NAME)
    _call(rec, f"false && launchctl load {p}", post="PostToolUseFailure", tid="a")     # never ran: not loaded
    _hook(rec, f"launchctl load {p}", tid="b")                                      # denied: no Post hook
    _call(rec, f"launchctl bootstrap gui/$(id -u) {p}", before=[ve], after=[ve], tid="c")  # already loaded
    _hook(rec, f"launchctl load {p}", event="PostToolUse", loaded=[ve], tid="d")   # a Post without its Pre
    assert [x["label"] for x in launchlog.read(rec)] == [REQ43]                    # the fixture's entry only
    assert ve not in [x["label"] for x in bg.find({}) if x["kind"] == "launchd"] and ["remove", ve] not in fos.calls
    _call(rec, f"launchctl submit -l new.job -- x; false", after=["new.job", ve], post="PostToolUseFailure", tid="e")
    assert [(x["label"], x["how"]) for x in launchlog.read(rec)][1:] == [("new.job", "submit")]  # failed call, new
    pend = rec + launchlog.PENDING
    assert os.listdir(pend) == [os.path.basename(launchlog._pending(rec, {"tool_use_id": "b"}, ""))]
    os.utime(os.path.join(pend, os.listdir(pend)[0]), (1, 1))
    launchlog.prune(rec, [])
    assert os.listdir(pend) == []                                                   # a denied call's file pruned


# --- the finder ----------------------------------------------------------------------------------------------------
def _ve_decoy(fos):
    fos.labels[VE] = PRINT.replace("{home}", fos.home).replace("req43-pipeline", "ve-own").replace("pid = 900",
                                                                                                   "pid = 950")
    fos.table[950] = (1, 950, fos.table[900][2], "/bin/zsh " + fos.home + "/scratch/req43/run.sh")


def test_stopall_launchlog_find_stops_recorded_loaded_only(fos):
    _ve_decoy(fos)
    got = [x["label"] for x in bg.find({}) if x["kind"] == "launchd"]
    assert got == [REQ43]                                              # recorded + loaded; Ve's same-shape job not
    nr = launchlog.notrec(fos.home)
    assert [(x["label"], x["why"]) for x in nr] == [(VE, launchlog.WHY)]
    fos.labels.pop(REQ43)                                              # recorded, no longer loaded: nothing
    assert [x for x in bg.find({}) if x["kind"] == "launchd"] == []


def test_stopall_launchlog_find_recorded_anywhere_own_agents_never(fos, tmp_path):
    fos.labels["com.other.job"] = "x = {\n\tprogram = /usr/local/bin/thing\n\tpid = 77\n}\n"     # not under a repo
    fos.labels["com.vahpem.ccbridge.board"] = fos.labels[REQ43]
    p = _plist(os.path.join(fos.home, "j.plist"), "com.byplist.job")                  # a plist under a ccbridge path
    fos.labels["com.byplist.job"] = f"x = {{\n\tpath = {p}\n\tprogram = /usr/bin/true\n}}\n"
    rec = os.path.join(fos.home, launchlog.NAME)
    launchlog.append(rec, [{"at": time.time(), "label": "com.other.job"},
                           {"at": time.time(), "label": "com.vahpem.ccbridge.board"},
                           {"at": time.time(), "label": None, "plist": p}])
    got = sorted(x["label"] for x in bg.find({}) if x["kind"] == "launchd")
    assert got == ["com.byplist.job", "com.other.job", REQ43]          # by label or plist; ccbridge's own never
    assert ["print", "gui/501/com.vahpem.ccbridge.board"] not in fos.calls


def test_stopall_launchlog_find_two_call_reload_of_ve_agent_listed_not_stopped(fos, tmp_path):
    """P7: Ve's agent unloaded in one Bash call and loaded again in the next is recorded; loaded from a plist outside
    ccbridge paths with its program outside too, it is listed (not by record), never stopped."""
    (tmp_path / "LaunchAgents").mkdir()
    p = _plist(tmp_path / "LaunchAgents" / f"{VE}.plist", VE)
    fos.labels[VE] = f"x = {{\n\tpath = {p}\n\tprogram = /usr/local/bin/ve-tool\n\tpid = 77\n}}\n"
    rec = os.path.join(fos.home, launchlog.NAME)
    _call(rec, f"launchctl bootout gui/$(id -u)/{VE}", before=[VE], after=[], tid="r1")
    _call(rec, f"launchctl bootstrap gui/$(id -u) {p}", before=[], after=[VE], tid="r2")
    assert VE in launchlog.recorded(launchlog.read(rec))[0]                  # recorded by the hook ...
    assert [x["label"] for x in bg.find({}) if x["kind"] == "launchd"] == [REQ43]   # ... but never stopped
    assert [(x["label"], x["why"]) for x in launchlog.notrec(fos.home)] == [(VE, launchlog.WHY_PLIST)]


def test_stopall_launchlog_find_unrecorded_listed_never_stopped(fos, monkeypatch, capsys):
    _real_parts_nothing_else(monkeypatch)
    _ve_decoy(fos)
    pre = stopall.stop_all("cli", dry_run=True)
    assert [b["label"] for b in pre["stopped"]["bg"] if b["kind"] == "launchd"] == [REQ43]
    assert [x["label"] for x in pre["notrec"]] == [VE]
    assert cli.main(["stop-all", "--yes", "--now", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert f"would stop launchd job {REQ43}" in out and f"launchd job {VE}" in out and launchlog.WHY in out
    res = stopall.stop_all("cli", mode="now")
    assert [x["label"] for x in res["notrec"]] == [VE]
    assert ["remove", VE] not in fos.calls and VE in fos.labels and 950 in fos.table
    assert not any(s[0] == 950 or s[1:2] == (950,) for s in fos.signals)
    assert [x["label"] for x in stopall.status()["notrec"]] == [VE]    # status lists it too
    stopall.restart_all("cli")
    assert ["remove", VE] not in fos.calls and not any(c[0] in ("submit", "bootstrap") and VE in c for c in fos.calls)


def test_stopall_launchlog_find_prunes_old_unloaded(fos):
    rec = os.path.join(fos.home, launchlog.NAME)
    old, now = time.time() - launchlog.KEEP_S - 60, time.time()
    launchlog.append(rec, [{"at": old, "label": "gone.old"}, {"at": now, "label": "gone.new"},
                           {"at": old, "label": REQ43}])
    bg.find({})
    left = [x["label"] for x in launchlog.read(rec)]
    assert "gone.old" not in left and "gone.new" in left and left.count(REQ43) == 2   # loaded: kept, however old
    assert stat.S_IMODE(os.stat(rec).st_mode) == 0o600


def test_stopall_launchlog_find_restart_rerecords(fos):
    rec = os.path.join(fos.home, launchlog.NAME)
    x = [x for x in bg.find({}) if x["kind"] == "launchd"][0]
    bg.stop(x)
    os.unlink(rec)                                                     # pruned while it was stopped
    assert bg.start(x, {}, "cli", "now")[0] == "started"
    assert [(e["label"], e["who"]) for e in launchlog.read(rec)] == [(REQ43, "restart-all")]
