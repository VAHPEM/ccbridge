# -*- coding: utf-8 -*-
"""`plan handoff --mine` with the real commands and a real pane (PTY host, launcher, ancestry identity) in a scratch home;
only the claude program is a stand-in: it runs the adopt its first message names. HANDOFF_MINE_SHOW=1 with `pytest -s`
prints the commands and what they printed."""
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest
import tmp_owner
from term_helpers import ROOT, stop_all_hosts, wait_until

from ccbridge import cli, orch_comm, orch_handoff, orch_ident, orch_owner, tasks, termrepos, termsess

CLAUDE = r"""#!%s
import os, re, shlex, subprocess, sys, time
tmp, root = %r, %r
if sys.argv[1:] == ["--help"]:      # asked before a start (ccbridge.autocompact): not a pane
    sys.exit()
msg = sys.argv[-1]
open(tmp + "/m", "w").write(msg)
os.rename(tmp + "/m", tmp + "/message")
def run(name, argv):
    p = subprocess.run([sys.executable, "-m", "ccbridge"] + argv, env=dict(os.environ, PYTHONPATH=root),
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    open(tmp + "/x", "w").write("%%d\n%%s" %% (p.returncode, p.stdout))
    os.rename(tmp + "/x", tmp + "/" + name)
end = time.time() + 120
while time.time() < end:
    if os.path.exists(tmp + "/go"):
        os.unlink(tmp + "/go")
        run("adopted", shlex.split(re.search(r"`ccbridge (plan adopt .*?)`", msg).group(1)))
        run("inbox", ["orch", "inbox"])
    time.sleep(0.05)
"""


@pytest.fixture
def short():
    """Directly under /tmp: a pane's socket path must stay <= 103 bytes, and the suite's own TMPDIR is deep."""
    d = Path(tmp_owner.folder("ccbhm", dir="/tmp"))
    yield d
    tmp_owner.remove(d)


@pytest.fixture
def home(short, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(short / "h"))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)   # this suite may run under a job
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 36000)
    fake = short / "claude"
    fake.write_text(CLAUDE % (sys.executable, str(short), str(ROOT)))
    fake.chmod(0o755)
    (short / "h").mkdir()
    (short / "h" / "config.json").write_text(json.dumps({"claude": str(fake), "beacon_runs": str(short / "runs"),
                                                         "term_chrome": False}))
    repo = short / "shop"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    termrepos.register(str(repo))
    yield short
    stop_all_hosts(short / "h")
    orch_ident.forget()


def test_handoff_mine_real_pane_from_dry_run_to_back(home, capsys):
    repo = os.path.realpath(home / "shop")

    def show(head, code, out):
        if os.environ.get("HANDOFF_MINE_SHOW"):
            with capsys.disabled():
                print(f"\n{head}\n{out.rstrip()}\n(exit {code})")

    def sh(who, *argv):
        orch_ident.forget()
        code = cli.main((["--as", who] if who else []) + [str(a) for a in argv])
        out = "".join(capsys.readouterr())
        orch_ident.forget()
        show(f"[{who or 'Ve'}] $ ccbridge {' '.join(shlex.quote(str(a)) for a in argv)}", code, out)
        return code, out

    def from_pane(name):
        assert wait_until((home / name).exists, timeout=60), name
        code, _, out = (home / name).read_text().partition("\n")
        show(f"[the pane] {name}:", code, out)
        return int(code), out

    def plan(title):
        p = tasks.new_task(title, mode="plan", repo=repo, workdir=repo, owner="app:chat")
        p.update(status="active")
        t = tasks.new_task(f"{title}: first task", repo=repo, plan=p.id, owner="app:chat")
        t.update(status="queued")
        return p, t
    (a, ta), (b, tb) = plan("checkout page"), plan("search box")

    def owners():
        return {t.data["owner"] for t in (a, ta, b, tb)}
    assert sh("app:chat", "orch", "status", "running two plans", "--repo", repo)[0] == 0
    assert sh("app:chat", "plan", "next", a.id, "merge the first task, then the payment form")[0] == 0
    assert sh("app:other", "orch", "msg", "app:chat", f"a question about {a.id}")[0] == 0
    (home / "note").write_text("The payment form needs a dry run first.\nVe wants it today.\n")

    code, out = sh("app:chat", "plan", "handoff", "--mine", a.id, b.id, "--dry-run")
    assert code == 0 and "would start shop/p1" in out and ta.id in out and not (home / "message").exists()
    code, out = sh("app:other", "plan", "handoff", "--mine", a.id)
    assert code == 2 and "is owned by app:chat" in out

    code, out = sh("app:chat", "plan", "handoff", "--mine", a.id, b.id, "--note-file", home / "note")
    assert code == 0, out
    assert wait_until((home / "message").exists, timeout=30)
    msg = (home / "message").read_text()
    show("[the pane] its first message:", 0, msg)
    assert all(x in msg for x in (a.id, b.id, ta.id, tb.id, "then the payment form", "Ve wants it today."))
    assert owners() == {"app:chat"}                         # until the pane has adopted
    assert f"offered: plan {a.id}" in sh("app:chat", "board")[1]

    (home / "go").write_text("")
    code, out = from_pane("adopted")
    assert code == 0 and owners() == {"shop/p1"}, out
    assert f"a question about {a.id}" in from_pane("inbox")[1]
    out = sh("app:chat", "board")[1]
    assert f"handed over: plan {a.id}" in out and "is shop/p1's now" in out
    code, out = sh("app:chat", "plan", "next", b.id, "too late")
    assert code == 2 and "shop/p1" in out and not b.data.get("next")

    assert sh("app:chat", "plan", "handoff", "--mine", "--back", a.id)[0] == 2      # Ve's alone
    code, out = sh(None, "plan", "handoff", "--mine", "--back", a.id, b.id)
    assert code == 0 and owners() == {"app:chat"}, out
    assert sh("app:chat", "plan", "next", b.id, "go on here")[0] == 0


def test_handoff_mine_start_check_holds_for_an_orphan_handoff_in_a_real_pane(home, capsys):
    """The host deletes spec.json: `started_ours` must still know its own start, and nobody else's."""
    repo = os.path.realpath(home / "shop")
    p = tasks.new_task("left alone", mode="plan", repo=repo, workdir=repo, owner="app:gone")
    p.update(status="active")
    orch_comm._update_status("app:gone", last_seen=time.time() - 3 * 3600)
    orch_ident.forget()
    code = cli.main(["plan", "handoff", p.id])
    out = "".join(capsys.readouterr())
    assert code == 0 and "started shop/p1" in out, out
    assert wait_until((home / "message").exists, timeout=30)
    msg, h = (home / "message").read_text(), p.data["handoff"]
    assert f"ccbridge plan adopt {p.id}" in msg and h["pane"] == 1
    assert not (termsess.pane_path(h["key"], 1) / "spec.json").exists()
    assert orch_handoff.started_ours(h["key"], 1, msg) and not orch_handoff.started_ours(h["key"], 1, "another start")
