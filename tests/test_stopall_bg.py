# -*- coding: utf-8 -*-
"""Stop all's detached background work (`stopall_bg`; plan stopall-1211 T2 part B): launchd user jobs under a ccbridge
repo or ~/.ccbridge (the REQ-43 case) and process trees re-parented to launchd that carry a ccbridge kill tag are found,
recorded, stopped (launchd: `launchctl remove`; processes: SIGTERM -> SIGKILL, identity-checked) and started again by
Restart all. Never ccbridge's own agents / processes, Ve's own processes or apps. Hermetic: a fake OS layer
(`stopall_bg.osl`): no real ps, kill or launchctl call."""
import json
import os
import signal

import pytest

import store_both
from ccbridge import cli, launchlog, procenv, proctree, stopall, stopall_bg as bg, stopall_parts as sp, tasks
from mac_only import mac_branch
from test_stopall import env  # noqa: F401  (the fixture)

T0, T1 = "Fri Dec 11 21:00:00 2026", "Fri Dec 11 21:01:00 2026"
TAG = proctree.TAG_VAR + "=" + "ab" * 16
PRINT = """gui/501/com.vahpem.req43-pipeline = {
\tactive count = 1
\tpath = (submitted by launchctl.4242)
\tstate = running
\tprogram = /bin/zsh
\targuments = {
\t\t/bin/zsh
\t\t{home}/scratch/req43/run.sh
\t}
\tworking directory = /
\tstdout path = {home}/scratch/req43/out.log
\tstderr path = {home}/scratch/req43/out.log
\tenvironment = {
\t\tPATH => /usr/bin:/bin
\t}
\tpid = 900
}
"""


@pytest.fixture(autouse=True)
def _mac_table():
    """The fake table is macOS's: the top of a detached tree shows no tag (`procenv.top`; Linux:
    test_linux_background_top.py)."""
    with mac_branch(procenv):
        yield


class FakeOS:
    def __init__(self, home):
        self.home = str(home)
        self.table = {
            900: (1, 900, T0, "/bin/zsh " + self.home + "/scratch/req43/run.sh"),           # the launchd job
            901: (900, 900, T0, "python train_lm.py"),
            500: (1, 500, T0, "/bin/zsh -c nohup python long.py"),                          # detached: tag below it
            501: (500, 500, T0, "python long.py " + TAG + " SECRET_TOKEN=x"),
            600: (1, 600, T0, "/usr/bin/python3 -m ccbridge.ptyhost /x " + TAG),            # a pane host: ccbridge's
            601: (600, 601, T0, "claude " + TAG),
            700: (1, 700, T0, "/opt/homebrew/bin/ollama serve"),                            # Ve's own: no tag
            800: (1, 800, T0, "/usr/bin/python3 -m ccbridge _runner /j " + TAG),            # a job runner
            810: (1, 810, T0, "/usr/bin/python3 /Users/ve/bin/ccbridge serve " + TAG),      # the board
        }
        self.labels = {"com.vahpem.req43-pipeline": PRINT.replace("{home}", self.home),
                       "com.vahpem.ccbridge.board": PRINT.replace("{home}", self.home).replace("req43-pipeline",
                                                                                                "ccbridge.board"),
                       "homebrew.mxcl.ollama": "x = {\n\tprogram = /opt/homebrew/bin/ollama\n\targuments = {\n"
                                               "\t\t/opt/homebrew/bin/ollama\n\t}\n}\n",
                       "com.apple.Finder": PRINT.replace("{home}", self.home)}
        self.calls, self.signals, self.spawns, self.dies_on = [], [], [], {signal.SIGTERM, signal.SIGKILL}
        self.fail_spawn = False

    def ps(self, env=True):
        if self.table is None:
            return None
        if env:
            return dict(self.table)
        return {p: (a, b, c, " ".join(w for w in d.split() if "=" not in w)) for p, (a, b, c, d) in self.table.items()}

    def procargs(self, pid):
        return (["/bin/zsh", "-c", "nohup python long.py"], {"PATH": "/usr/bin", "HF_HOME": "/h", "API_KEY": "s",
                                                             "CLAUDE_CODE_SESSION_ID": "c", proctree.TAG_VAR: "ab" * 16})

    def files(self, pid):
        return {"cwd": self.home, "1": self.home + "/long.log"}

    def uid(self):
        return 501

    def launchctl(self, args):
        self.calls.append(list(args))
        if args == ["list"]:
            return 0, "PID\tStatus\tLabel\n" + "".join(f"1\t0\t{k}\n" for k in self.labels), ""
        if args[0] == "print":
            t = self.labels.get(args[1].rsplit("/", 1)[1])
            return (0, t, "") if t else (113, "", "not found")
        if args[0] == "list":
            return (0, "{}", "") if args[1] in self.labels else (113, "", "Could not find service")
        if args[0] == "remove":
            self.labels.pop(args[1], None)
            for p in (900, 901):
                self.table.pop(p, None)
            return 0, "", ""
        return 0, "", ""

    def _sig(self, pid, sig):
        self.signals.append((pid, sig))
        if sig in self.dies_on:
            self.table.pop(pid, None)

    def kill(self, pid, sig):
        self._sig(pid, sig)

    def killpg(self, pgid, sig):
        self.signals.append(("group", pgid, sig))
        if sig in self.dies_on:
            for p in [p for p, r in self.table.items() if r[1] == pgid]:
                self.table.pop(p)

    def spawn(self, argv, cwd, env, out, err):
        if self.fail_spawn:
            raise OSError("no such file")
        self.spawns.append((argv, cwd, env, out, err))
        return 7777


@pytest.fixture
def fos(env, monkeypatch):  # noqa: F811
    home = os.path.realpath(os.environ["CCBRIDGE_HOME"])
    os.makedirs(home, exist_ok=True)
    f = FakeOS(home)
    monkeypatch.setattr(bg, "osl", f)
    clock = [1000.0]
    monkeypatch.setattr(bg, "_now", lambda: clock[0])
    monkeypatch.setattr(bg, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(bg, "roots", lambda: {home})
    launchlog.append(os.path.join(home, launchlog.NAME), [{"at": 1000.0, "how": "submit", "who": "pane",   # T3: by
                                                           "label": "com.vahpem.req43-pipeline"}])       # record
    return f


def _found():
    return bg.find({})


def test_stopall_bg_finds_launchd_job_under_ccbridge_home_only(fos):
    got = [x for x in _found() if x["kind"] == "launchd"]
    assert [x["label"] for x in got] == ["com.vahpem.req43-pipeline"]      # not ccbridge's own, Ollama, Apple
    x = got[0]
    assert x["args"] == ["/bin/zsh", fos.home + "/scratch/req43/run.sh"] and x["program"] == "/bin/zsh"
    assert x["out"] == fos.home + "/scratch/req43/out.log" and x["pid"] == 900 and x["plist"] is None
    assert sorted(p for p, _s in x["tree"]) == [900, 901]
    assert ["print", "gui/501/com.vahpem.ccbridge.board"] not in fos.calls   # never even looked at
    assert ["print", "gui/501/com.apple.Finder"] not in fos.calls


def test_stopall_bg_finds_tagged_tree_reparented_to_launchd(fos):
    got = [x for x in _found() if x["kind"] == "proc"]
    assert [x["pid"] for x in got] == [500]                 # not the pane host, a job runner, the board or Ollama
    x = got[0]
    assert x["argv"] == ["/bin/zsh", "-c", "nohup python long.py"] and x["cwd"] == fos.home
    assert x["out"] == fos.home + "/long.log" and sorted(p for p, _s in x["tree"]) == [500, 501]
    assert x["env"] == {"PATH": "/usr/bin", "HF_HOME": "/h", proctree.TAG_VAR: "ab" * 16}   # secrets, wiring dropped


def test_stopall_bg_ps_failure_is_could_not_look(fos):
    fos.table = None
    with pytest.raises(RuntimeError, match="could not look"):
        _found()
    found, errors = sp.find({}, only="bg")
    assert found["bg"] == [] and errors == ["bg: could not look: RuntimeError: ps failed: could not look"]


def _ps_fails_after_sigterm(fos):
    real = fos.killpg

    def killpg(pgid, sig):
        real(pgid, sig)
        fos.table = None                                   # ps fails from now on
    fos.killpg = killpg


def test_stopall_bg_ps_failure_after_sigterm_is_unsure_never_gone(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    fos.dies_on = set()
    _ps_fails_after_sigterm(fos)
    t0 = bg._now()
    got, errors = sp.stop_everything({}, found={"bg": [x]})
    assert bg._now() - t0 >= bg.TERM_WAIT_S                # looked again until the wait's end
    assert any(s[-1] == signal.SIGTERM for s in fos.signals) and not any(s[-1] == signal.SIGKILL for s in fos.signals)
    assert got["bg"] == [x] and len(errors) == 1 and "could not look" in errors[0]   # recorded AND reported
    assert issubclass(bg.Unsure, RuntimeError)


def test_stopall_bg_ps_failure_never_starts_twice(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    y = [x for x in _found() if x["kind"] == "launchd"][0]
    fos.table = None
    assert bg.start(x, {}, "cli", "now") == ("failed", "ps failed: could not look whether it still runs; not started")
    assert bg.start(y, {}, "cli", "now")[0] == "failed"
    assert fos.spawns == [] and not any(c[0] in ("submit", "bootstrap") for c in fos.calls)


def test_stopall_bg_kill_left_ps_failure_reported(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    fos.dies_on = set()
    bg.stop(x, soft=True)
    fos.table = None
    with pytest.raises(RuntimeError, match="could not look; SIGKILL not sent to background process 500"):
        bg.kill_left([x])
    assert not any(s[-1] == signal.SIGKILL for s in fos.signals)


def test_stopall_bg_repo_path_arg_not_taken_for_ccbridge(fos):
    fos.table[520] = (1, 520, T0, "/usr/bin/python3 bench.py --repo /Users/someone/ccbridge " + TAG)
    fos.table[530] = (1, 530, T0, "git -C /Users/vahpem/ccbridge gc " + TAG)
    assert sorted(x["pid"] for x in _found() if x["kind"] == "proc") == [500, 520, 530]
    for own in ("/usr/bin/python3 -m ccbridge.ptyhost /x", "/usr/bin/python3 /Users/ve/bin/ccbridge serve",
                "ccbridge tick", "/Users/ve/bin/ccbridge watch", "python3 -I -m ccbridge _runner /j",
                "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12 -m ccbridge.mergeq_run r"):
        assert bg.CCB_CMD.search(own), own


def test_stopall_bg_env_not_served_and_private(fos, monkeypatch):
    _real_parts_nothing_else(monkeypatch)
    secret = {"GITHUB_PAT": "ghp_x1", "DATABASE_URL": "postgres://u:pw_x2@h/db", "MY_DSN": "dsn_x3", "NPM_RC": "npm_x4",
              "PIP_INDEX": "https://u:pw_x5@pypi/simple", "LANG": "en_US.UTF-8", "TMPDIR": "/t"}
    fos.procargs = lambda pid: (["/bin/zsh", "-c", "nohup python long.py"], dict(secret, PATH="/usr/bin"))
    old = os.umask(0o022)
    try:
        stopall.stop_all("cli", mode="now")
    finally:
        os.umask(old)
    f = stopall.path() if not tasks.on() else stopall.path().with_name(store_both.doc(stopall.path())["private"])
    assert os.stat(f).st_mode & 0o077 == 0                   # 0600: argv / cwd / env of background work
    rec = [x for x in stopall.read()["stopped"]["bg"] if x["kind"] == "proc"][0]
    assert rec["env"] == {"PATH": "/usr/bin", "LANG": "en_US.UTF-8", "TMPDIR": "/t"}   # an allowlist
    served = json.dumps(stopall.status())
    assert '"env"' not in served and '"argv"' not in served and "long.py" in served
    for v in ("ghp_x1", "pw_x2", "dsn_x3", "npm_x4", "pw_x5"):
        assert v not in f.read_text() and v not in served


def test_stopall_bg_parse_print_and_under():
    i = bg.parse_print(PRINT.replace("{home}", "/h"))
    assert i["program"] == "/bin/zsh" and i["args"] == ["/bin/zsh", "/h/scratch/req43/run.sh"] and i["pid"] == 900
    assert i["cwd"] == "/" and i["path"] == "(submitted by launchctl.4242)"
    assert bg.under("/h/x", {"/h"}) and bg.under("/h", {"/h"}) and not bg.under("/hx/y", {"/h"})
    assert not bg.under("relative/h", {"/h"}) and not bg.under(None, {"/h"})


def test_stopall_bg_stop_launchd_is_remove_not_kill(fos):
    x = [x for x in _found() if x["kind"] == "launchd"][0]
    assert bg.stop(x) is x
    assert ["remove", "com.vahpem.req43-pipeline"] in fos.calls and fos.signals == []   # launchd would restart it


def test_stopall_bg_stop_proc_term_then_kill_by_group(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    fos.dies_on = {signal.SIGKILL}                           # ignores SIGTERM
    bg.stop(x)
    assert ("group", 500, signal.SIGTERM) in fos.signals and ("group", 500, signal.SIGKILL) in fos.signals
    assert fos.signals.index(("group", 500, signal.SIGTERM)) < fos.signals.index(("group", 500, signal.SIGKILL))
    assert 500 not in fos.table and 501 not in fos.table


def test_stopall_bg_soft_stop_then_kill_left_at_the_deadline(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    fos.dies_on = set()
    bg.stop(x, soft=True)
    assert all(s[-1] == signal.SIGTERM for s in fos.signals)          # time to save
    assert bg.kill_left([x]) == [bg.label(x)]
    assert any(s[-1] == signal.SIGKILL for s in fos.signals)


def test_stopall_bg_reused_pid_never_signalled(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    fos.table[500] = (1, 500, T1, "someone else")             # the pid now belongs to another process
    fos.table[501] = (1, 501, T1, "someone else too")
    assert bg.stop(x) is None and fos.signals == []


def test_stopall_bg_restart_launchd_submit_and_plist_bootstrap(fos, tmp_path):
    x = [x for x in _found() if x["kind"] == "launchd"][0]
    bg.stop(x)
    assert bg.start(x, {}, "cli", "now") == ("started", "launchctl submit")
    sub = fos.calls[-1]
    assert sub[:3] == ["submit", "-l", "com.vahpem.req43-pipeline"] and "-o" in sub and "-e" in sub
    assert sub[sub.index("--") + 1:] == ["/bin/zsh", fos.home + "/scratch/req43/run.sh"]
    plist = tmp_path / "a.plist"
    plist.write_text("<plist/>")
    y = dict(x, label="com.x.y", plist=str(plist), tree=[])
    assert bg.start(y, {}, "cli", "now")[0] == "started" and fos.calls[-1] == ["bootstrap", "gui/501", str(plist)]
    assert bg.start(dict(x, label="homebrew.mxcl.ollama", tree=[]), {}, "cli", "now") == \
        ("skipped", "launchd has the job already")


def test_stopall_bg_restart_proc_detached_from_record_failure_reported(fos):
    x = [x for x in _found() if x["kind"] == "proc"][0]
    assert bg.start(x, {}, "cli", "now")[0] == "skipped"               # still running: never started twice
    bg.stop(x)
    assert bg.start(x, {}, "cli", "now") == ("started", "pid 7777")
    argv, cwd, envd, out, _err = fos.spawns[-1]
    assert argv == x["argv"] and cwd == fos.home and envd == x["env"] and out == fos.home + "/long.log"
    fos.fail_spawn = True
    assert bg.start(x, {}, "cli", "now") == ("failed", "OSError: no such file")
    assert bg.start(dict(x, argv=None), {}, "cli", "now")[0] == "failed"
    assert bg.start(dict(x, cwd="/nope/gone"), {}, "cli", "now")[1].startswith("its folder is gone")


def _real_parts_nothing_else(monkeypatch):
    monkeypatch.setattr(stopall, "parts", None)
    for name in ("live_jobs", "live_panes", "live_merge"):
        monkeypatch.setattr(sp, name, lambda: [])
    monkeypatch.setattr(sp, "live_vms", lambda cfg: [])


def test_stopall_bg_stop_all_records_lists_and_restart_all_starts_again(fos, monkeypatch, capsys):
    _real_parts_nothing_else(monkeypatch)
    pre = stopall.stop_all("cli", dry_run=True)
    assert [b["what"] for b in pre["stopped"]["bg"]] == ["launchd job com.vahpem.req43-pipeline",
                                                         "background process 500 (/bin/zsh -c nohup python long.py)"]
    assert cli.main(["stop-all", "--yes", "--now", "--dry-run"]) == 0
    assert "would stop launchd job com.vahpem.req43-pipeline" in capsys.readouterr().out
    res = stopall.stop_all("cli", mode="now")
    assert len(res["stopped"]["bg"]) == 2 and stopall.read()["state"] == "stopped"
    rec = stopall.read()["stopped"]["bg"]
    assert rec[0]["label"] == "com.vahpem.req43-pipeline" and rec[0]["args"][1].endswith("run.sh")
    assert rec[1]["argv"] == ["/bin/zsh", "-c", "nohup python long.py"] and rec[1]["env"]["HF_HOME"] == "/h"
    assert [x.get("label") or x.get("pid") for x in stopall.status()["stopped"]["bg"]] == \
        ["com.vahpem.req43-pipeline", 500]                     # status() lists them
    assert fos.labels.get("com.vahpem.req43-pipeline") is None and 500 not in fos.table
    out = stopall.restart_all("cli")
    assert [b["what"] for b in out["started"]["bg"]] == ["launchd job com.vahpem.req43-pipeline",
                                                         "background process 500 (/bin/zsh -c nohup python long.py)"]
    assert any(c[0] == "submit" for c in fos.calls) and len(fos.spawns) == 1
    assert stopall.read()["stopped"]["bg"] == [] and out["errors"] == []


def test_stopall_bg_restart_failure_reported_never_fatal(fos, monkeypatch):
    _real_parts_nothing_else(monkeypatch)
    stopall.stop_all("cli", mode="now")
    fos.fail_spawn = True
    out = stopall.restart_all("cli")
    assert out["errors"] == ["background process 500 (/bin/zsh -c nohup python long.py): OSError: no such file"]
    assert [b["what"] for b in out["started"]["bg"]] == ["launchd job com.vahpem.req43-pipeline"]
    left = stopall.read()["stopped"]["bg"]
    assert [x["pid"] for x in left] == [500]                  # kept for the next Restart all
    assert stopall.read()["state"] == "running"


def test_stopall_bg_safe_stop_sigterms_once_and_waits(fos, monkeypatch):
    _real_parts_nothing_else(monkeypatch)
    from ccbridge import stopall_safe
    fos.dies_on = set()                                       # they take their time to save
    res = stopall.stop_all("board")
    assert stopall.read()["state"] == "stopping" and len(res["stopped"]["bg"]) == 2
    assert ["remove", "com.vahpem.req43-pipeline"] in fos.calls
    n = len(fos.signals)
    assert n and all(s[-1] == signal.SIGTERM for s in fos.signals)
    assert [r["why"] for r in res["stopping"]["running"]] == ["got SIGTERM, may be saving"] * 2
    assert stopall_safe.step() == "waiting" and len(fos.signals) == n    # never signalled twice
    fos.table.pop(500), fos.table.pop(501)                     # it saved and exited
    assert stopall_safe.step() == "done" and stopall.read()["state"] == "stopped"
    assert json.dumps(stopall.read()["stopped"]["bg"]).count('"kind"') == 2
