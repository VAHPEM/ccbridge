# -*- coding: utf-8 -*-
"""tests/run_linux.sh, the core suite in a Kali container. Only a fake `docker` runs here (first on PATH, and
CCBRIDGE_DOCKER_DIRS keeps the script off the real one): it records each call, keeps a copy of what the container would
see, and plays the container's own script against it in a scratch home with a fake `python3`."""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ccbridge import harness  # noqa: E402

SCRIPT = ROOT / "tests" / "run_linux.sh"
DOCKERFILE = ROOT / "tests" / "run_linux.Dockerfile"

FAKE_DOCKER = r"""#!%s
import json, os, shutil, signal, subprocess, sys, time
out, args = os.environ["FAKE_OUT"], sys.argv[1:]
rec = {"args": args, "stdin": sys.stdin.read() if args[0] == "build" else None}
if args[0] == "run":
    src = [a for a in args if a.startswith("type=bind")][0].split("source=")[1].split(",")[0]
    rec["stage"], rec["stage_mode"] = src, os.stat(src).st_mode & 0o777
    shutil.copytree(src, os.path.join(out, "stage"), symlinks=True)
with open(os.path.join(out, "calls"), "a") as fh:
    fh.write(json.dumps(rec) + "\n")
if args[0] == "rm" and not os.path.exists(os.path.join(out, "stage-at-rm")):
    with open(os.path.join(out, "stage-at-rm"), "w") as fh:
        fh.write(" ".join(os.listdir(os.path.join(os.environ["HOME"], ".cache", "ccbridge-linux"))))
if args[0] == "rm" and os.path.exists(os.path.join(out, "late-container")):
    os.unlink(os.path.join(out, "late-container"))
if args[0] in ("version", "build"):
    sys.exit(int(os.environ.get("FAKE_" + args[0].upper(), "0")))
if args[0] == "run":
    if os.environ.get("FAKE_HANG"):
        late = os.path.join(out, "late-container")      # the daemon finishes creating it when the client is gone
        signal.signal(signal.SIGTERM, lambda *a: (open(late, "w").close(), os._exit(143)))
        open(os.path.join(out, "hanging"), "w").close()
        time.sleep(60)
    i = args.index("-c")
    home = os.path.join(out, "container-home")
    os.mkdir(home)
    env = {"HOME": home, "PATH": os.path.join(out, "cbin") + ":/usr/bin:/bin", "FAKE_OUT": out,
           "FAKE_RC": os.environ.get("FAKE_RC", "0")}
    sys.exit(subprocess.call(["/bin/bash", "-c", args[i + 1].replace("/src/.", src + "/.")] + args[i + 2:], env=env))
""" % sys.executable

FAKE_PYTHON = r"""#!%s
import json, os, subprocess, sys
def git(*a):
    return subprocess.run(("git",) + a, stdout=subprocess.PIPE, universal_newlines=True).stdout
with open(os.path.join(os.environ["FAKE_OUT"], "pytest.json"), "w") as fh:
    json.dump({"args": sys.argv[1:], "cwd": os.getcwd(), "mast": os.environ["CCBRIDGE_MAST_SRC"],
               "top": git("rev-parse", "--show-toplevel").strip(), "files": git("ls-files").splitlines(),
               "status": git("status", "--porcelain")}, fh)
sys.exit(int(os.environ["FAKE_RC"]))
""" % sys.executable


def system_path(tmp):
    """The system's programs without its docker: where one is installed, a test without the fake would reach it and build
    a real image. -> a PATH."""
    dirs = ("/usr/bin", "/bin")
    if not any(os.path.lexists(os.path.join(d, "docker")) for d in dirs):
        return ":".join(dirs)
    links = tmp / "system"
    links.mkdir()
    for d in dirs:
        for name in os.listdir(d):
            if name != "docker" and not os.path.lexists(str(links / name)):
                os.symlink(os.path.join(d, name), str(links / name))
    return str(links)


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


class TestRunLinuxScript(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-runlinux-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home, self.out, self.bin = self.tmp / "home", self.tmp / "out", self.tmp / "bin"
        self.home.mkdir()
        self.out.mkdir()
        self.system = system_path(self.tmp)
        write(self.bin / "docker", FAKE_DOCKER, 0o755)
        write(self.out / "cbin" / "python3", FAKE_PYTHON, 0o755)
        # a tree of its own: a test sees exactly the files it made
        self.tree = self.repo(self.home / "wt")
        for rel in ("tests/run_linux.sh", "tests/sibling.sh", "tests/run_linux.Dockerfile", "ccbridge/harness.py",
                    "ccbridge/testenv_files.py"):
            (self.tree / rel).parent.mkdir(exist_ok=True)
            shutil.copy2(str(ROOT / rel), str(self.tree / rel))
        write(self.tree / ".gitignore", "ignored/\n")
        write(self.tree / "kept.py", "old\n")
        write(self.tree / "gone.py", "x\n")
        self.git(self.tree, "add", "-A")
        self.git(self.tree, "commit", "-q", "-m", "one")

    def git(self, d, *a):
        subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@localhost", *a], check=True,
                       stdout=subprocess.DEVNULL)

    def repo(self, d):
        d.mkdir(parents=True)
        self.git(d, "init", "-q")
        return d

    def env(self, **extra):
        return dict({"HOME": str(self.home), "PATH": f"{self.bin}:{self.system}", "FAKE_OUT": str(self.out),
                     "CCBRIDGE_DOCKER_DIRS": str(self.tmp / "none")}, **extra)

    def run_it(self, *args, **extra):
        return subprocess.run([str(self.tree / "tests" / "run_linux.sh"), *args], env=self.env(**extra), cwd="/",
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)

    def calls(self, what=None):
        f = self.out / "calls"
        got = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [c for c in got if c["args"][0] == what] if what else got

    def pytest(self):
        return json.loads((self.out / "pytest.json").read_text())

    def opt(self, args, name):
        return args[args.index(name) + 1]

    def stages(self):
        d = self.home / ".cache" / "ccbridge-linux"
        return list(d.iterdir()) if d.exists() else []

    def test_defaults(self):
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        run = self.calls("run")[0]["args"]
        self.assertEqual((self.opt(run, "--memory"), self.opt(run, "--memory-swap"), self.opt(run, "--cpus")),
                         ("1500m", "1500m", "2"))
        self.assertEqual(self.opt(run, "--network"), "none")
        self.assertEqual(self.opt(run, "--add-host"), "api.anthropic.com:127.0.0.1")    # else `recover` waits 10 min
        self.assertIn(self.opt(run, "--platform"), ("linux/arm64", "linux/amd64"))
        self.assertIn("--rm", run)
        self.assertEqual(self.pytest()["args"], ["-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"])
        self.assertEqual(self.stages(), [], "the snapshot is removed")

    def test_options_and_pytest_args(self):
        p = self.run_it("--platform", "linux/amd64", "--memory=2g", "--cpus", "1", "tests/test_x.py", "-k", "a or b")
        self.assertEqual(p.returncode, 0, p.stderr)
        run, build = self.calls("run")[0]["args"], self.calls("build")[0]["args"]
        self.assertEqual([self.opt(a, "--platform") for a in (run, build)], ["linux/amd64"] * 2)
        self.assertEqual((self.opt(run, "--memory"), self.opt(run, "--cpus")), ("2g", "1"))
        self.assertEqual(self.pytest()["args"][5:], ["tests/test_x.py", "-k", "a or b"])
        self.assertIn(self.opt(build, "-t"), run)

    def test_bad_usage(self):
        for args in (("--platform", "windows/amd64"), ("--platform",), ("--memory", "")):
            with self.subTest(args):
                p = self.run_it(*args)
                self.assertEqual((p.returncode, len(p.stderr.splitlines())), (2, 1), p.stderr)
        self.assertEqual(self.calls(), [])

    def test_exit_code_is_pytests(self):
        for rc in (1, 5):
            with self.subTest(rc):
                shutil.rmtree(str(self.out / "stage"), True)
                shutil.rmtree(str(self.out / "container-home"), True)
                self.assertEqual(self.run_it(FAKE_RC=str(rc)).returncode, rc)
        self.assertEqual(self.stages(), [])

    def test_no_docker(self):
        (self.bin / "docker").unlink()
        p = self.run_it()
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
        self.assertIn("docker not found", p.stderr)

    def test_no_daemon(self):
        p = self.run_it(FAKE_VERSION="1")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(len(p.stderr.splitlines()), 1, p.stderr)
        self.assertIn("no daemon", p.stderr)
        self.assertEqual([c["args"][0] for c in self.calls()], ["version"])

    def test_failed_build_runs_nothing(self):
        p = self.run_it(FAKE_BUILD="1")
        self.assertEqual(p.returncode, 125)
        self.assertEqual(self.calls("run"), [])
        self.assertEqual(self.stages(), [])

    def test_docker_outside_a_short_path(self):
        far = self.tmp / "far"
        far.mkdir()
        (self.bin / "docker").rename(far / "docker")
        self.assertEqual(self.run_it(CCBRIDGE_DOCKER_DIRS=str(far)).returncode, 0)
        self.assertIn("${CCBRIDGE_DOCKER_DIRS-/opt/homebrew/bin:/usr/local/bin}", SCRIPT.read_text())

    def test_the_tree_as_it_is_now_in_a_repo_of_its_own(self):
        write(self.tree / "kept.py", "changed, not committed\n")
        write(self.tree / "new file.py", "untracked\n")
        (self.tree / "gone.py").unlink()
        os.symlink("kept.py", str(self.tree / "link.py"))

        def listing():
            return sorted(str(p) for p in self.tree.rglob("*") if ".git" not in p.parts)
        before = listing()
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        got, work = self.pytest(), self.out / "container-home" / "src" / "ccbridge"
        self.assertEqual((got["cwd"], got["top"], got["status"]), (str(work), str(work), ""))
        self.assertEqual((work / "kept.py").read_text(), "changed, not committed\n")
        self.assertIn("new file.py", got["files"])
        self.assertNotIn("gone.py", got["files"])
        self.assertEqual(os.readlink(str(work / "link.py")), "kept.py")
        self.assertTrue(os.access(str(work / "tests" / "run_linux.sh"), os.X_OK))
        self.assertTrue((work / ".git").is_dir())
        self.assertEqual(listing(), before, "nothing written to the checkout")

    def test_a_linked_worktree(self):
        wt = self.home / "linked"
        self.git(self.tree, "worktree", "add", "-q", str(wt))
        self.tree = wt
        self.assertTrue((wt / ".git").is_file())
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue((self.out / "container-home" / "src" / "ccbridge" / ".git").is_dir())

    def test_no_secret_enters_the_container(self):
        wired = [f for f in harness.WIRED_FILES if f != harness.RULES_FILE] + [harness.SETUP_RECORD]
        for rel in [".env", ".env.local", "deploy/lab.pem", "id_rsa", "ignored/notes.txt", "prod.env",
                    "prod.env.local", "id_ecdsa", "id_ecdsa_sk", "id_dsa", ".npmrc", ".pypirc", "sub/.git-credentials",
                    "credentials.json", "credentials-lab.json", ".credentials.json", ".aws/config",
                    ".ssh/config", ".envrc", ".env~", ".pgpass", "k.ppk", ".docker/config.json", ".kube/config",
                    ".config/gh/hosts.yml",
                    "lab_ed25519", "my-secret.json", "passwords", "token.txt", "service-account.json"] + wired:
            write(self.tree / rel, "sk-secret\n")
        for rel in (".claude/x", ".ccbridge/term/x", ".ssh/id_ed25519"):
            write(self.home / rel, "sk-secret\n")
        write(self.tree / "credentials.py", "source\n")
        p = self.run_it(ANTHROPIC_API_KEY="sk-secret", CLAUDE_CODE_OAUTH_TOKEN="sk-secret")
        self.assertEqual(p.returncode, 0, p.stderr)
        files = [f for f in (self.out / "stage").rglob("*") if f.is_file()]
        self.assertIn("credentials.py", [f.name for f in files], "source is not a secret")
        self.assertIn("left out (looks like a secret): prod.env\n", p.stderr)
        self.assertEqual([str(f) for f in files if b"sk-secret" in f.read_bytes()], [])
        run = self.calls("run")[0]
        self.assertEqual([a for a in run["args"] if a in ("-v", "--volume", "-e", "--env", "--env-file", "--privileged",
                                                          "-u", "--user")], [])
        mounts = [run["args"][i + 1] for i, a in enumerate(run["args"]) if a == "--mount"]
        self.assertEqual(mounts, [f"type=bind,source={run['stage']},target=/src,readonly"])
        self.assertTrue(run["stage"].startswith(str(self.home / ".cache" / "ccbridge-linux")))
        self.assertEqual(run["stage_mode"] & 0o055, 0o055, "another uid can read it")
        self.assertNotIn("sk-secret", json.dumps([c["args"] for c in self.calls()]))

    def test_a_new_file_needs_a_source_ending_or_git_add(self):
        write(self.tree / "notes.txt", "new\n")
        write(self.tree / "fixture.json", "{}\n")
        self.git(self.tree, "add", "fixture.json")
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("git add takes it in): notes.txt\n", p.stderr)
        names = {f.name for f in (self.out / "stage").rglob("*")}
        self.assertTrue({"fixture.json", "run_linux.Dockerfile"} <= names, names)
        self.assertNotIn("notes.txt", names)
        for rel in (".pgpass", "lab.ppk"):                  # a known name stays out, tracked or not
            write(self.tree / rel, "x\n")
            self.git(self.tree, "add", "-f", rel)
        shutil.rmtree(str(self.out / "stage"))
        shutil.rmtree(str(self.out / "container-home"), True)
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse({".pgpass", "lab.ppk"} & {f.name for f in (self.out / "stage").rglob("*")})

    def test_plugins_go_in_when_there(self):
        mast = self.repo(self.home / "ccbridge-mast")
        write(mast / "ccbridge_mast" / "__init__.py", "")
        self.git(mast, "add", "-A")
        write(mast / "scratch.txt", "not tracked\n")
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        inside = self.out / "container-home" / "src" / "ccbridge-mast"
        self.assertEqual(self.pytest()["mast"], str(inside))
        self.assertTrue((inside / "ccbridge_mast" / "__init__.py").is_file())
        self.assertFalse((inside / "scratch.txt").exists())
        self.assertIn("no ccbridge-tokaudit checkout", p.stderr)

    def test_a_linked_plugin_checkout_goes_in(self):
        """The caller names the checkout: a link there is followed, unlike one inside a tree."""
        mast = self.repo(self.tmp / "real-mast")
        write(mast / "a.py", "x = 1\n")
        self.git(mast, "add", "-A")
        os.symlink(str(mast), str(self.home / "ccbridge-mast"))
        p = self.run_it()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue((self.out / "container-home" / "src" / "ccbridge-mast" / "a.py").is_file())

    def stopped(self):
        p = subprocess.Popen([str(self.tree / "tests" / "run_linux.sh")], env=self.env(FAKE_HANG="1"), cwd="/",
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            end = time.time() + 30
            while not (self.out / "hanging").exists() and time.time() < end:
                time.sleep(0.05)
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(timeout=20), 130)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()

    def test_a_stop_removes_the_snapshot_before_it_waits_for_docker(self):
        """The wait takes 2 s; a caller may send SIGKILL after 1 s, and nothing would remove the sources then."""
        self.stopped()
        self.assertEqual((self.out / "stage-at-rm").read_text(), "")

    def test_a_stopped_script_stops_the_container(self):
        self.stopped()
        name = self.opt(self.calls("run")[0]["args"], "--name")
        self.assertEqual(self.calls("kill")[0]["args"], ["kill", name])
        self.assertEqual(self.calls("rm")[0]["args"], ["rm", "-f", name])
        self.assertFalse((self.out / "late-container").exists(), "created after the kill: it would run to its end")
        self.assertEqual(self.stages(), [])

    def test_a_snapshot_left_by_a_killed_run_is_removed_after_a_day(self):
        d = self.home / ".cache" / "ccbridge-linux"
        for name, hours in (("run-old", 25), ("run-now", 23), ("mine", 99)):
            write(d / name / "ccbridge" / "x.py", "x\n", 0o444)
            os.utime(str(d / name), (time.time() - hours * 3600,) * 2)
        p = self.run_it()
        self.assertEqual((p.returncode, "find" in p.stderr), (0, False), p.stderr)
        self.assertEqual(sorted(x.name for x in self.stages()), ["mine", "run-now"])

    def test_dockerfile(self):
        self.assertEqual(self.run_it().returncode, 0)
        build = self.calls("build")[0]
        self.assertEqual(build["args"][-1], "-", "no build context")
        text = build["stdin"]
        self.assertEqual(text, DOCKERFILE.read_text())
        lines = [x for x in text.splitlines() if x and not x.startswith("#")]
        self.assertEqual(lines[0], "FROM kalilinux/kali-rolling")
        self.assertEqual([x.split()[1] for x in lines if x.startswith("USER ")], ["tester"])
        self.assertFalse([x for x in lines if x.startswith(("COPY", "ADD", "ARG"))])
        for pkg in ("python3-pytest", "git", "procps"):
            self.assertIn(pkg, text)


if __name__ == "__main__":
    unittest.main()
