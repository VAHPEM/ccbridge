# -*- coding: utf-8 -*-
"""A scratch machine for the box's tests (`test_box_*.py`): a user's home with made-up secrets, a ccbridge home inside it, a repository
with two worktrees, box=on. Everything in a temp folder; the real home and ccbridge home are never written."""
import ctypes
import json
import subprocess
import sys

import pytest

from ccbridge import box, config, reqbg_bwrap


def _cannot():
    """Why no box can stand on this machine, "" when one can. Not asked of `box.py`: a broken box must fail its tests, not skip them."""
    if not sys.platform.startswith("linux"):
        return "not Linux"
    try:
        for _ in range(reqbg_bwrap.STARTS):         # a mount of another program's that went meanwhile says nothing about this machine
            p = subprocess.run([box.BWRAP, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"], capture_output=True, timeout=60)
            if not p.returncode:
                break
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    if p.returncode:
        return p.stderr.decode("utf-8", "replace").strip() or f"bwrap: exit {p.returncode}"
    return "" if ctypes.CDLL(None).syscall(444, None, ctypes.c_size_t(0), 1) >= 6 else "no Landlock scopes (Linux 6.12)"


_WHY = _cannot()
real_box = pytest.mark.skipif(bool(_WHY), reason=f"the box cannot stand here: {_WHY}")
PASSWORD, KEY = "made-up-password", "made-up-key"


def git(cwd, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "-c", "core.hooksPath=/dev/null", *a], cwd=str(cwd),
                   check=True, capture_output=True)


class World:
    def __init__(self, tmp, monkeypatch, **cfg):
        self.tmp, self.user = tmp, tmp / "u"
        self.H = self.user / ".ccbridge"
        self.H.mkdir(parents=True)
        monkeypatch.setenv("HOME", str(self.user))
        monkeypatch.setenv("CCBRIDGE_HOME", str(self.H))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(self.user / ".claude"))
        self.set(**dict({"box": "on"}, **cfg))
        self.secrets = {}
        for name, text in (("store/factory.pass", PASSWORD), ("spool/x.json", "{}"), ("term/board.secret", KEY),
                           ("tasks/t-other/spec.md", "another task")):
            self.secrets[name] = self.file(self.H / name, text)
        for name in (".ssh/id_ed25519", ".config/gh/hosts.yml", ".docker/config.json", ".gnupg/k", ".labhand/k", ".claude/.credentials.json"):
            self.secrets[name] = self.file(self.user / name, KEY)
        self.repo = self.user / "repo"
        self.file(self.repo / "a.py", "x = 1\n")
        self.file(self.repo / ".env", KEY)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "a.py")
        git(self.repo, "commit", "-q", "-m", "x")
        self.wt, self.other = self.H / "worktrees" / "t", self.H / "worktrees" / "other"
        for w in (self.wt, self.other):
            git(self.repo, "worktree", "add", "-q", "--detach", str(w))
        self.dotgit = self.repo / ".git"

    def set(self, **cfg):
        (self.H / "config.json").write_text(json.dumps(cfg))

    @staticmethod
    def file(p, text):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def task(self, tid, **data):
        self.file(self.H / "tasks" / tid / "task.json", json.dumps(dict({"id": tid, "workdir": str(self.wt), "jobs": []}, **data)))
        return self.H / "tasks" / tid


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def run(b, argv, cwd="/", timeout=60, **kw):
    """(exit code, stdout, stderr) of `argv` in the box `b`."""
    p = box.popen(b, [str(a) for a in argv], str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)
    out, err = p.communicate(timeout=timeout)
    return p.returncode, out, err


def ask(b, code, *args, cwd="/", **kw):
    """What a small Python program prints as JSON from inside the box; it finds `args` in A."""
    code = "import json, os, socket, sys\nA = json.loads(sys.argv[1])\n" + code
    got, out, err = run(b, [box.PYTHON, "-I", "-c", code, json.dumps(args)], cwd, **kw)
    assert got == 0, (got, out, err)
    return json.loads(out)


def cfg():
    return config.load()


def no_bwrap(monkeypatch):
    """A machine without bubblewrap."""
    monkeypatch.setattr(box, "BWRAP", "/nonexistent/bwrap")
