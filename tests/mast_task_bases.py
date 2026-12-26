# -*- coding: utf-8 -*-
"""Mast test bases the CORE tests use (fail closed, repo-test scratch, Terminal-secret deny): copies of the parts of
the ccbridge-mast checkout's test helpers they need (`test_mast_wiring`, `test_mast_auto`, `test_mast_repo_test_wiring`,
`test_mast_rev3`, `test_mast_rev5`), so no core test imports a plugin test module. Plugin modules come through
`ccbridge.ext.mast()` (`plugin_checkouts.mast`), loaded when a test runs, never at import."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugin_checkouts  # noqa: E402
from test_resources import ResBase  # noqa: E402

import tmp_owner  # noqa: E402
from ccbridge import config, jobs, tasks  # noqa: E402

try:
    import tomllib  # noqa: F401
    TOMLLIB = True
except ImportError:     # macOS /usr/bin/python3 (3.9): the fake mast CLI has no Python either, so no wiring here
    TOMLLIB = False
WIRES = unittest.skipUnless(TOMLLIB, "the --mast wiring checks its policy copy with tomllib (Python 3.11+)")
WHY = "the test checks the direct lab wiring"

MCP = ".mcp" + ".json"
SETTINGS = os.path.join(".claude", "settings.local.json")
POLICY = """# test policy
mode = "envelope"

[audit]
enabled = true
path = "~/.mast/audit/{session}.jsonl"   # moved into the run dir by ccbridge

[taint]
enabled = true

[upstreams.labhand]
command = "/bin/echo"
args = ["-m", "labhand.mcp_server"]

[upstreams.labhand.tools.vm_status]
channel = "trusted"
"""

FAKE_MAST = r'''#!/usr/bin/env python3
"""fake `mast taint scan|mark`: a store is {"phrases": [[text, source], ...]}; marks use token f00dfeed."""
import json, os, sys, time
a = sys.argv[1:]
if os.environ.get("FAKE_MAST_SLEEP"):
    time.sleep(float(os.environ["FAKE_MAST_SLEEP"]))
if os.environ.get("FAKE_MAST_LOG"):
    with open(os.environ["FAKE_MAST_LOG"], "a") as fh:
        fh.write(json.dumps(a) + "\n")
if a[:1] != ["taint"] or a[1] not in ("scan", "mark"):
    sys.exit(2)
store = a[a.index("--store") + 1]
if not os.path.exists(store):
    print(f"store not found: {store}", file=sys.stderr); sys.exit(2)
out = a[a.index("-o") + 1] if "-o" in a else None
rest = [x for i, x in enumerate(a[2:], 2) if not x.startswith("-") and a[i - 1] not in ("--store", "-o")]
text = open(rest[-1], encoding="utf-8").read()
spans = []
try:
    phrases = json.load(open(store))["phrases"]
except Exception as e:   # like mast: an error never exits 1
    print(f"error: {e}", file=sys.stderr); sys.exit(2)
for phrase, src in phrases:
    i = text.find(phrase)
    while i >= 0:
        spans.append((i, i + len(phrase), src)); i = text.find(phrase, i + 1)
spans.sort()
if a[1] == "scan":
    print(json.dumps({"spans": [{"start": s, "end": e, "sources": [src], "shingles": 3} for s, e, src in spans]}))
else:
    res, pos = [], 0
    for s, e, src in spans:
        res += [text[pos:s], "⟦untrusted-quote src=%s token=f00dfeed⟧" % src, text[s:e],
                "⟦/untrusted-quote token=f00dfeed⟧"]; pos = e
    open(out, "w", encoding="utf-8").write("".join(res) + text[pos:])
sys.exit(1 if spans else 0)
'''


def fake_labhand(d):
    """A made-up labhand checkout at `d` (what `mast_sandbox.require_checkout` looks for). -> its path."""
    (Path(d) / "labhand").mkdir(parents=True, exist_ok=True)
    (Path(d) / "labhand" / "mcp_server.py").write_text("")
    return str(d)


def lab_policy(lab, text=POLICY):
    """`text` with the labhand upstream started from `lab`: Mast refuses a policy that names no checkout."""
    return text.replace("[upstreams.labhand]\n", f'[upstreams.labhand]\ncwd = "{lab}"\n', 1)


def fake_mast(d):
    p = Path(d) / "mast"
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(0o755)
    return str(p)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@x")
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class MastTaskBase(ResBase):
    LAB_OPT_OUT = False     # these tests choose --mast / --no-mast themselves

    def setUp(self):
        super().setUp()
        self.policy = self.tmp / "policy.toml"
        self.policy.write_text(lab_policy(fake_labhand(self.tmp / "lab-checkout")))
        self.mast_bin = fake_mast(self.tmp)
        self.env.update(CCBRIDGE_MAST_BIN=self.mast_bin)

    def setups(self):
        log = getattr(self, "beacon_log", None)
        if not log or not log.exists():
            return []
        return [c for c in (json.loads(x) for x in log.read_text().splitlines()) if c and c[0] == "setup-project"]

    def files(self, wd):
        mcp = json.loads((Path(wd) / MCP).read_text())
        sp = Path(wd) / SETTINGS
        return mcp, (json.loads(sp.read_text()) if sp.exists() else {})


class AutoBase(MastTaskBase):
    def setUp(self):
        super().setUp()
        self.cc("config", f"mast_policy={self.policy}")     # never the real ~/mast policy

    def beacon_job(self, *more, env=None, check=True):
        d = self.tmp / f"bj{len(jobs.all_jobs())}"
        d.mkdir(exist_ok=True)
        return d, self.cc("beacon", "--cwd", str(d), "--checklist", str(self.ck), "--no-window", *more,
                          extra_env=env, check=check)

    def state(self):
        """What a refused start must leave unchanged: tasks, jobs, worktrees, beacon runs. Read under the CLI's
        env (`self.env`): this process's own lacks its worktrees / runs overrides and would list the real folders."""
        with mock.patch.dict(os.environ, self.env, clear=True):
            out = {"tasks": sorted(t.id for t in tasks.all_tasks()), "jobs": sorted(j.id for j in jobs.all_jobs())}
            cfg = config.load()
            for key in ("worktrees_dir", "beacon_runs"):
                p = config.expand(cfg[key])
                out[key] = sorted(os.listdir(p)) if os.path.isdir(p) else []
        return out

    def decisions(self, t):
        p = t.p("decisions.md")
        return p.read_text() if p.exists() else ""


class RepoTestBase(AutoBase):
    def git_repo(self):
        d = self.dir()
        git(d, "init", "-q")
        (d / "a.py").write_text("x = 1\n")
        git(d, "add", "a.py")
        git(d, "commit", "-qm", "base")
        (d / "b.py").write_text("y = 1\n")
        git(d, "add", "b.py")
        git(d, "commit", "-qm", "second")
        return d

    def rt_task(self, *more, repo=None, check=True):
        repo = repo or self.git_repo()
        before = {t.id for t in tasks.all_tasks()}
        p = self.cc("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--allow-labhand", *more, check=check)
        new = [t for t in tasks.all_tasks() if t.id not in before]
        return (new[0] if new else None), p


class Rev3Unit(unittest.TestCase):
    """A fake home with labhand's layout, a beacon_home with its symlinks, a project and a run dir."""

    def setUp(self):
        self.root = Path(tmp_owner.folder("rev3-"))
        self.addCleanup(tmp_owner.remove, self.root)
        self.home = self.root / "home"
        lab = self.home / "labhand"
        (lab / ".ssh_keys").mkdir(parents=True)
        (lab / ".ssh_keys" / "dualvm_ed25519").write_text("KEY")
        (lab / ".env").write_text("KALI_HOST=192.168.64.5\nWIN_HOST='192.168.64.10'\nTOKEN=x\n")
        (lab / ".env.research").write_text("x")
        self.bhome = self.home / "beacon-frozen"
        self.bhome.mkdir()
        os.symlink("../labhand/.env", self.bhome / ".env")
        os.symlink("../labhand/.ssh_keys", self.bhome / ".ssh_keys")
        self.project, self.run = self.root / "proj", self.root / "run"
        self.project.mkdir()
        self.run.mkdir()
        self.lab = fake_labhand(lab)
        self.policy = self.root / "policy.toml"
        self.policy.write_text(lab_policy(self.lab))
        self.bin = self.root / "mast"
        self.bin.write_text(FAKE_MAST)
        self.bin.chmod(0o755)
        p = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)
        self.saved = []

    def wire(self, record=None):
        info = {"policy": str(self.policy), "bin": str(self.bin)}
        return plugin_checkouts.mast("mast").wire(str(self.project), str(self.run), info, record, self.saved.append,
                                                  beacon_home=str(self.bhome))

    def settings(self):
        return json.loads((self.project / SETTINGS).read_text())

    def real(self, p):
        return os.path.realpath(str(p))


class Rev5Unit(Rev3Unit):
    """Rev3's fake home plus the venvs, the Mast tree, the beacon wrapper and CCBRIDGE_HOME of a real Mac."""

    def setUp(self):
        super().setUp()
        h = self.home
        real_lab = self.root / "elsewhere" / "lab-venv"           # ~/venvs/lab is a symlink: both spellings
        (real_lab / "bin").mkdir(parents=True)
        (real_lab / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (h / "venvs").mkdir()
        os.symlink(real_lab, h / "venvs" / "lab")
        (h / "venvs" / "hook" / "bin").mkdir(parents=True)
        (h / "venvs" / "hook" / "pyvenv.cfg").write_text("")
        (self.bhome / "py").write_text(f"#!/bin/sh\nexec {h}/venvs/hook/bin/python -P \"$@\"\n")
        self.ccb = h / ".ccbridge"
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.ccb)})
        p.start()
        self.addCleanup(p.stop)
        (self.ccb / "tasks").mkdir(parents=True)
        (self.ccb / "worktrees").mkdir()
        (self.ccb / "config.json").write_text(json.dumps({"beacon_python": str(self.bhome / "py")}))
        (h / "mast" / "mast").mkdir(parents=True)
        (h / "mast" / "examples").mkdir()
        self.policy = h / "mast" / "examples" / "policy-labhand.toml"
        self.policy.write_text(lab_policy(self.lab).replace('"/bin/echo"', '"~/venvs/lab/bin/python"'))
        os.makedirs(h / "venvs" / "mast" / "bin")
        self.bin = h / "venvs" / "mast" / "bin" / "mast"
        self.bin.write_text(f"#!{h}/venvs/mast/bin/python3.12\nprint('x')\n")
        self.bin.chmod(0o755)

    def written(self):
        st = self.settings()
        return st, st["sandbox"]["filesystem"]["denyWrite"], st["permissions"]["deny"]
