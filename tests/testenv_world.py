# -*- coding: utf-8 -*-
"""For the tests of `ccbridge test`: a scratch product repository, a ccbridge home, and a fake `docker` that keeps images and
containers as files, records every call and holds a "running" container until it is told to end."""
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import hermetic_env

ROOT = Path(__file__).resolve().parent.parent

FAKE = r"""#!%s
import json, os, select, shutil, sys, time
W, args = os.environ["FAKE_DOCKER"], sys.argv[1:]
def path(*p): return os.path.join(W, *p)
def flag(name): return os.path.exists(path(name))
def labels(a): return dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "--label")
def opt(a, name): return a[a.index(name) + 1]
with open(path("calls"), "a") as fh:
    fh.write(json.dumps(args) + "\n")
if flag("down"):
    print("Cannot connect to the Docker daemon", file=sys.stderr); sys.exit(1)
what = args[0]
if what == "build":
    n = len(os.listdir(path("builds")))
    with open(path("builds", "%%d.tar" %% n), "wb") as fh:
        shutil.copyfileobj(sys.stdin.buffer, fh)
    if flag("build-hangs"):
        open(path("building"), "w").close(); time.sleep(60)
    if flag("build-slow"): time.sleep(1)
    if flag("build-fails"):
        print("step 3 broke"); sys.exit(1)
    with open(path("images", opt(args, "-t").replace(":", "@")), "w") as fh:
        json.dump(labels(args), fh)
elif what == "image":
    if args[1] == "inspect":
        if not os.path.exists(path("images", args[2].replace(":", "@"))): sys.exit(1)
        if "--format" in args: print(open(path("volumes")).read() if flag("volumes") else "null")
    if args[1] == "rm": os.unlink(path("images", args[2].replace(":", "@")))
    if args[1] == "ls":
        k, v = opt(args, "--filter")[len("label="):].split("=")
        for f in sorted(os.listdir(path("images"))):
            if json.load(open(path("images", f))).get(k) == v: print(f.replace("@", ":"))
elif what == "ps":
    f = opt(args, "--filter")
    for c in sorted(os.listdir(path("containers"))):
        if c.endswith(".new"): continue
        try: lab = json.load(open(path("containers", c)))
        except FileNotFoundError: continue
        if f.startswith("name="):
            if c == f[len("name=^/?"):-1]: print(c)
        elif f.split("=", 1)[1] in lab:
            print("\t".join([c, lab.get("ccbridge.test.owner", ""), lab.get("ccbridge.test.repo", "")]))
elif what == "rm":
    try: os.unlink(path("containers", args[-1]))
    except FileNotFoundError: sys.exit(1)
elif what == "run":
    name = opt(args, "--name")
    src = [a for a in args if a.startswith("type=bind")][0].split("source=")[1].split(",")[0]
    shutil.copytree(src, path("stage-" + name), symlinks=True)
    if flag("late"):                    # the daemon needs a while to create it: a `rm` before that finds nothing
        open(path("creating"), "w").close(); time.sleep(1.5)
    mine = path("containers", name)
    with open(mine + ".new", "w") as fh: json.dump(labels(args), fh)
    os.rename(mine + ".new", mine)
    print("tests say hello", flush=True)
    if flag("big"): sys.stdout.write("".join("%%07d\n" %% i for i in range(int(open(path("big")).read())))); sys.stdout.flush()
    while flag("hang") and os.path.exists(mine):
        if select.select([0], [], [], 0.05)[0] and not os.read(0, 1): os._exit(1)     # ccbridge is gone: a leftover
    if not os.path.exists(mine): sys.exit(137)
    os.unlink(mine)
    sys.exit(int(open(path("rc")).read()) if flag("rc") else 0)
""" % sys.executable

ENV = {"command": ["python", "-m", "pytest", "-q"], "default": ["tests"], "inputs": ["pyproject.toml", "third_party"],
       "new": [".json"], "memory": "1g", "cpus": 2, "timeout": 60}

# The caller is the test itself, which may run below a job: who may ask is tested on `cli_test.cmd_test`.
CALL = """import sys
from ccbridge import testenv
try:
    sys.exit(testenv.run(sys.argv[1], sys.argv[3:], sys.argv[2] == "tree"))
except testenv.SetupError as e:
    testenv.say(str(e))
    sys.exit(e.code)
"""


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def git(d, *a):
    return subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@localhost", *a], check=True,
                          stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()


def wait_for(what, seconds=30):
    end_ = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end_, "it did not happen in time"
        time.sleep(0.02)


class World:
    def __init__(self, tmp, name="product", env=ENV, dockerfile="FROM scratch\n", fake=True):
        self.tmp, self.name = Path(os.path.realpath(str(tmp))), name
        self.home, self.fake, self.repo = self.tmp / "ccb", self.tmp / "docker", self.tmp / name
        self.home.mkdir()
        for d in ("builds", "images", "containers"):
            (self.fake / d).mkdir(parents=True)
        (self.tmp / "bin").mkdir()
        if fake:
            write(self.tmp / "bin" / "docker", FAKE, 0o755)
        write(self.home / "config.json", json.dumps({"test_env": [name]}))
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        write(self.repo / "tests/container/env.json", json.dumps(env))
        write(self.repo / "tests/container/Dockerfile", dockerfile)
        write(self.repo / "pyproject.toml", "[project]\n")
        write(self.repo / "third_party/lib/a.py", "A = 1\n")
        write(self.repo / "app.py", "x = 1\n")
        write(self.repo / ".gitignore", "ignored/\n")
        self.commit()

    def commit(self, message="one"):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)

    def worktree(self, name="wt"):
        git(self.repo, "worktree", "add", "-q", str(self.tmp / name))
        return self.tmp / name

    def env(self, **more):
        env = dict(os.environ)
        hermetic_env.scrub(env)
        env.update({"PATH": f"{self.tmp / 'bin'}:{env['PATH']}", "CCBRIDGE_HOME": str(self.home), "PYTHONPATH": str(ROOT),
                    "FAKE_DOCKER": str(self.fake)})
        return dict(env, **more)

    def argv(self, *args, repo=None):
        tree = "tree" if "--env-from-tree" in args else "main"
        return [sys.executable, "-c", CALL, str(repo or self.repo), tree, *(a for a in args if a != "--env-from-tree")]

    def run(self, *args, repo=None, **more):
        """-> the finished process; `out`: stdout and stderr together, in their order."""
        p = subprocess.run(self.argv(*args, repo=repo), env=self.env(**more), stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, universal_newlines=True, timeout=120)
        p.out = p.stdout
        return p

    def start(self, *args, repo=None):
        def signals():                      # a suite in the background of a shell has SIGINT ignored, and children inherit it
            for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(s, signal.SIG_DFL)
        return subprocess.Popen(self.argv(*args, repo=repo), env=self.env(), stdout=subprocess.DEVNULL, preexec_fn=signals,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)

    def flag(self, name, text=""):
        (self.fake / name).write_text(text)

    def calls(self, *what):
        f = self.fake / "calls"
        got = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [c for c in got if tuple(c[:len(what)]) == what]

    def containers(self):
        return sorted(x for x in os.listdir(str(self.fake / "containers")) if not x.endswith(".new"))

    def images(self):
        return sorted(x.replace("@", ":") for x in os.listdir(str(self.fake / "images")))

    def built(self, n=0):
        with tarfile.open(str(self.fake / "builds" / f"{n}.tar")) as tar:
            return {m.name: (tar.extractfile(m).read().decode() if m.isfile() else "-> " + m.linkname) for m in tar}

    def stage(self):
        """The one run's snapshot, as its container saw it."""
        (d,) = self.fake.glob("stage-*")
        return d

    def snapshots(self):
        return sorted(p.name for p in (self.home / "testenv").glob("run-*"))


def end(p):
    if p.poll() is None:
        os.kill(p.pid, signal.SIGKILL)
    p.wait()
