# -*- coding: utf-8 -*-
"""The repo-test gate plugin (`ccbridge/mast_repotest.py`): Mast's own `CallContext` / `Decision` are faked (no Mast
import); the uploads are checked against a real git repo (base commit, a snapshot made by the worker prompt's own
command, a commit with another parent)."""
import dataclasses
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ccbridge import mast_repotest  # noqa: E402


@dataclasses.dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    facts: dict = dataclasses.field(default_factory=dict)


class DefaultGate:
    def __init__(self, options=None):
        self.options = options

    def check(self, ctx):
        return Decision("confirm" if ctx.consequential and ctx.tainted else "allow", "default gate")


def fake_mast():
    gate = types.ModuleType("mast.gateway.gate")
    gate.Decision, gate.DefaultGate = Decision, DefaultGate
    pkg, gw = types.ModuleType("mast"), types.ModuleType("mast.gateway")
    pkg.gateway, gw.gate = gw, gate
    return {"mast": pkg, "mast.gateway": gw, "mast.gateway.gate": gate}


def ctx(tool, upstream="labhand", compromised=None, pin="ok", tainted=True, **arguments):
    return types.SimpleNamespace(session_id="s", call_id="c1", upstream=upstream, tool=tool, arguments=arguments,
                                 tool_meta={}, channel="untrusted", consequential=True, tainted=tainted,
                                 untrusted_history=(), compromised=compromised, pin=pin)


def git(cwd, *args, env=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t",
             GIT_COMMITTER_EMAIL="t@x", **(env or {}))
    return subprocess.run(["git", "-C", str(cwd)] + list(args), check=True, capture_output=True, env=e).stdout


class RepoTestBase(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(sys.modules, fake_mast())
        p.start()
        self.addCleanup(p.stop)
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.tmp = Path(os.path.realpath(self._td.name))
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        git(self.wt, "init", "-q")
        (self.wt / "a.py").write_text("print(1)\n")
        git(self.wt, "add", "a.py")
        git(self.wt, "commit", "-qm", "base")
        self.base = git(self.wt, "rev-parse", "HEAD").decode().strip()
        self.stage = self.wt / "tmp" / "repo-test"
        self.stage.mkdir(parents=True)
        self.gate = mast_repotest.RepoTestGate({"hosts": ["kali", "windows"], "commits": [], "base": self.base,
                                                "worktree": str(self.wt), "task": "t1", "vm_dir": "ccb-t1",
                                                "downloads": str(self.tmp / "dl"),
                                                "stage": str(self.tmp / "run" / "mast" / "stage"),
                                                "git_dir": str(self.wt / ".git")})
        self.staged = self.tmp / "run" / "mast" / "stage"

    def archive(self, commit, name=None, env=None):
        out = self.stage / (name or f"{commit}.tar")
        out.write_bytes(git(self.wt, "archive", "--format=tar", commit, env=env))
        return out

    def up(self, local, name="ccb-t1/repo.tar", host="kali"):
        return self.gate.check(ctx("upload_file", local_path=str(local), name=name, host=host))

    def send(self, local, name="ccb-t1/repo.tar", host="kali"):
        """Both steps of an upload: staged (denied with the copy's path), then the staged copy -> its decision."""
        d = self.up(local, name=name, host=host)
        if d.facts.get("rule") != "staged":
            return d
        self.assertTrue(d.reason.startswith("repo-test: staged:"), d.reason)
        return self.up(d.facts["staged"], name=name, host=host)

    def assertDenied(self, d, *words):
        self.assertEqual(d.action, "deny", d)
        self.assertTrue(d.reason.startswith("repo-test:"), d.reason)
        for w in words:
            self.assertIn(w, d.reason)


class TestRepoTestDenied(RepoTestBase):
    def test_non_test_tools_denied(self):
        for tool in ("vm_revert", "vm_stop", "vm_snapshot", "win_key", "linux_capa"):
            d = self.gate.check(ctx(tool, host="kali"))
            self.assertDenied(d, tool)
            self.assertEqual(d.facts["rule"], "denied-tool")

    def test_other_host_and_no_host_denied(self):
        self.assertDenied(self.gate.check(ctx("run_cmd", host="flare", command="id")), "run_cmd", "flare")
        d = self.gate.check(ctx("run_cmd", command="id"))
        self.assertDenied(d, "run_cmd", "host")
        self.assertEqual(d.facts["rule"], "no-host")

    def test_download_on_other_host_denied(self):
        self.assertDenied(self.gate.check(ctx("download_file", path="out.txt", host="flare")), "download_file")

    def test_download_dest_outside_downloads_denied(self):
        d = self.gate.check(ctx("download_file", path="x", host="kali", dest=str(Path.home() / "Library/LaunchAgents"
                                                                               / "x.plist"), overwrite=True,
                                max_bytes=10))
        self.assertDenied(d, "download_file", "goes only into")

    def test_disposable_vm_start_denied(self):
        self.assertDenied(self.gate.check(ctx("vm_start", host="kali", disposable=True)), "disposable")

    def test_tripwire_and_unpinned_deny_even_exec(self):
        self.assertDenied(self.gate.check(ctx("run_cmd", host="kali", command="id", compromised="canary:x")),
                          "tripwire")
        for pin in ("changed", "new"):
            self.assertDenied(self.gate.check(ctx("run_cmd", host="kali", command="id", pin=pin)), "pinned")

    def test_other_upstream_gets_default_gate(self):
        self.assertEqual(self.gate.check(ctx("anything", upstream="other")).reason, "default gate")


class TestRepoTestAllowed(RepoTestBase):
    def test_exec_on_task_host_in_tainted_session(self):
        for tool, args in (("run_cmd", {"command": "pytest -q"}), ("run_script", {"script": "ls"}),
                           ("job_start", {"name": "t", "command": "pytest"})):
            d = self.gate.check(ctx(tool, host="windows", tainted=True, **args))
            self.assertEqual((d.action, d.facts["rule"], d.facts["host"]), ("allow", "exec", "windows"))
            self.assertTrue(d.reason.startswith("repo-test:"))
        for tool in ("vm_status", "job_poll", "read_file"):
            self.assertEqual(self.gate.check(ctx(tool, host="kali")).action, "allow")

    def test_vm_start_non_disposable(self):
        for extra in ({}, {"disposable": False}):
            d = self.gate.check(ctx("vm_start", host="kali", **extra))
            self.assertEqual((d.action, d.facts["rule"]), ("allow", "start"))

    def test_download_on_task_host_logged(self):
        d = self.gate.check(ctx("download_file", path="results/out.txt", host="kali", max_bytes=1000))
        self.assertEqual(d.action, "allow")
        self.assertEqual((d.facts["rule"], d.facts["host"], d.facts["path"], d.facts["max_bytes"]),
                         ("download", "kali", "results/out.txt", 1000))
        self.assertEqual(d.facts["local"], str(self.tmp / "dl" / "kali" / "out.txt"))
        d = self.gate.check(ctx("download_file", path="o", host="kali", dest=str(self.tmp / "dl" / "kali" / "o"),
                                max_bytes=5))
        self.assertEqual((d.action, d.facts["local"]), ("allow", str(self.tmp / "dl" / "kali" / "o")))

    def test_download_relative_dest_refused(self):                       # R6 P7
        (self.tmp / "dl" / "kali").mkdir(parents=True)
        for dest in ("dl/kali/out.txt", "./dl/kali/", "../../../labhand-downloads/kali/out.txt"):
            d = self.gate.check(ctx("download_file", path="out.txt", host="kali", dest=dest, max_bytes=9))
            self.assertDenied(d, "must be an absolute path")
        d = self.gate.check(ctx("download_file", path="r/out.txt", host="kali", dest=str(self.tmp / "dl" / "kali"),
                                max_bytes=9))                            # an absolute folder: the file inside it
        self.assertEqual((d.action, d.facts["local"]), ("allow", str(self.tmp / "dl" / "kali" / "out.txt")))

    def test_download_size_logged(self):                                 # R6 P8
        for cap in (None, 0, -1, "9", True, mast_repotest.MAX_DOWNLOAD + 1):
            d = self.gate.check(ctx("download_file", path="out.txt", host="kali", max_bytes=cap))
            self.assertDenied(d, "needs `max_bytes`")
        d = self.gate.check(ctx("download_file", path="res/out.txt", host="kali", max_bytes=4096))
        self.assertEqual((d.action, d.facts["size_max"]), ("allow", 4096))
        self.assertNotIn("downloaded", d.facts)
        d = self.gate.check(ctx("run_cmd", host="kali", cmd="true"))      # nothing written yet: nothing logged
        self.assertNotIn("downloaded", d.facts)
        target = self.tmp / "dl" / "kali" / "out.txt"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"x" * 1234)                                  # what labhand wrote
        d = self.gate.check(ctx("vm_status", host="kali"))
        self.assertEqual(d.facts["downloaded"], [{"host": "kali", "path": "res/out.txt", "local": str(target),
                                                  "size": 1234}])
        self.assertNotIn("downloaded", self.gate.check(ctx("vm_status", host="kali")).facts)   # logged once

    def test_upload_of_base_archive(self):
        d = self.send(self.archive(self.base))
        self.assertEqual(d.action, "allow", d.reason)
        self.assertEqual((d.facts["rule"], d.facts["commit"], d.facts["snapshot"]), ("upload", self.base, False))
        self.assertEqual(len(d.facts["sha256"]), 64)

    def test_upload_of_snapshot_by_the_prompt_command(self):
        (self.wt / "a.py").write_text("print(2)\n")          # a change
        (self.wt / "new_test.py").write_text("x = 1\n")      # an untracked file
        (self.wt / ".gitignore").write_text("ignored.txt\n")
        (self.wt / "ignored.txt").write_text("secret\n")
        head_before = git(self.wt, "rev-parse", "HEAD")
        idx = self.wt / ".git" / "index"
        idx_before = idx.read_bytes()
        out = subprocess.run(["/bin/sh", "-c", mast_repotest.snapshot_cmd(self.base)], cwd=self.wt,
                             capture_output=True, text=True, env=dict(os.environ, GIT_AUTHOR_NAME="t",
                             GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x"))
        self.assertEqual(out.returncode, 0, out.stderr)
        commit = out.stdout.strip().splitlines()[-1]
        self.assertEqual((git(self.wt, "rev-parse", "HEAD"), idx.read_bytes()), (head_before, idx_before))
        tar = self.stage / f"{commit}.tar"
        import tarfile
        with tarfile.open(tar) as tf:
            names = tf.getnames()
        self.assertIn("new_test.py", names)
        self.assertNotIn("ignored.txt", names)
        self.assertFalse(any(n.startswith("tmp/") for n in names), names)
        d = self.send(tar)
        self.assertEqual(d.action, "allow", d.reason)
        self.assertEqual((d.facts["commit"], d.facts["snapshot"]), (commit, True))


class TestRepoTestBadUploads(RepoTestBase):
    def other_parent_commit(self):
        (self.wt / "b.py").write_text("y\n")
        git(self.wt, "add", "b.py")
        git(self.wt, "commit", "-qm", "second")
        second = git(self.wt, "rev-parse", "HEAD").decode().strip()
        tree = git(self.wt, "write-tree").decode().strip()
        return git(self.wt, "commit-tree", tree, "-p", second, "-m", "x").decode().strip(), second

    def test_commit_with_another_parent_refused(self):
        commit, second = self.other_parent_commit()
        self.assertDenied(self.up(self.archive(commit)), "upload refused", "neither")
        self.assertEqual(self.send(self.archive(second)).action, "allow")     # its only parent is the base

    def test_tar_outside_stage_refused(self):
        tar = self.archive(self.base)
        out = self.wt / "repo.tar"
        out.write_bytes(tar.read_bytes())
        self.assertDenied(self.up(out), "upload refused", "inside")
        link = self.stage / "link.tar"
        link.symlink_to(out)
        self.assertDenied(self.up(link), "upload refused", "inside")
        self.assertDenied(self.up("tmp/repo-test/" + tar.name), "absolute")

    def test_one_byte_changed_refused(self):
        tar = self.archive(self.base)
        data = bytearray(tar.read_bytes())
        i = data.index(b"print(1)")
        data[i + 6] = ord("9")
        tar.write_bytes(bytes(data))
        self.assertDenied(self.up(tar), "upload refused", "differs")

    def test_driver_file_and_bad_name_refused(self):
        drv = self.stage / "final.py"
        drv.write_text("print('x')\n")
        self.assertDenied(self.up(drv), "upload refused", ".tar")
        tar = self.archive(self.base)
        for name in ("other/repo.tar", "/tmp/repo.tar", "ccb-t1/../x.tar", "repo.tar", None):
            self.assertDenied(self.up(tar, name=name), "upload refused", "name")

    def test_unknown_commit_and_other_host_refused(self):
        tar = self.archive(self.base)
        self.assertDenied(self.up(tar, host="flare"), "flare")
        fake = self.stage / "fake.tar"
        fake.write_bytes(tar.read_bytes().replace(self.base.encode(), b"0" * 40, 1))
        self.assertDenied(self.up(fake), "upload refused", "does not exist")


class TestRepoTestStageThenUpload(RepoTestBase):
    """P4: labhand opens `local_path` after the gate's check; only an unswappable staged copy uploads."""

    def test_stage_then_upload_first_call_denied_with_checked_copy(self):
        tar = self.archive(self.base)
        d = self.up(tar)
        self.assertDenied(d, "staged:", "call upload_file again", str(self.staged))
        self.assertEqual((d.facts["rule"], d.facts["commit"]), ("staged", self.base))
        copy = Path(d.facts["staged"])
        self.assertEqual((copy.parent, copy.name), (self.staged, d.facts["sha256"] + ".tar"))
        self.assertEqual(copy.read_bytes(), tar.read_bytes())
        self.assertEqual(oct(copy.stat().st_mode & 0o777), "0o400")
        self.assertEqual(sorted(p.name for p in self.staged.iterdir()), [copy.name])     # no .part left

    def test_stage_then_upload_staged_path_uploads(self):
        tar = self.archive(self.base)
        staged = self.up(tar).facts["staged"]
        d = self.up(staged)
        self.assertEqual((d.action, d.facts["rule"], d.facts["staged"], d.facts["commit"]),
                         ("allow", "upload", staged, self.base), d.reason)

    def test_stage_then_upload_outbox_swapped_after_staging_uploads_checked_copy(self):
        tar = self.archive(self.base)
        original = tar.read_bytes()
        first = self.up(tar)
        tar.write_bytes(b"swapped: another file\n")                  # the worker swaps its file after the check
        d = self.up(first.facts["staged"])
        self.assertEqual(d.action, "allow", d.reason)
        self.assertEqual(d.facts["sha256"], first.facts["sha256"])
        self.assertEqual(Path(first.facts["staged"]).read_bytes(), original)
        self.assertDenied(self.up(tar), "upload refused")              # the swapped file itself never uploads

    def test_stage_then_upload_symlink_to_staged_copy_refused(self):
        staged = Path(self.up(self.archive(self.base)).facts["staged"])
        for link in (self.stage / "link.tar", self.wt / "link.tar", self.staged / ("0" * 64 + ".tar")):
            link.symlink_to(staged)
            self.assertDenied(self.up(link), "upload refused")

    def test_stage_then_upload_changed_or_unnamed_staged_file_refused(self):
        staged = Path(self.up(self.archive(self.base)).facts["staged"])
        os.chmod(staged, 0o600)
        data = bytearray(staged.read_bytes())
        data[data.index(b"print(1)") + 6] = ord("9")
        staged.write_bytes(bytes(data))                                 # (the worker cannot: sandbox denyWrite)
        self.assertDenied(self.up(staged), "upload refused", "differs")
        other = self.staged / "x.tar"
        other.write_bytes(self.archive(self.base).read_bytes())
        self.assertDenied(self.up(other), "upload refused", "not a staged copy")
        alias = self.wt / "alias"                                       # a symlinked folder the worker could swap
        alias.symlink_to(self.staged, target_is_directory=True)
        self.assertDenied(self.up(alias / staged.name), "not a staged copy")

    def test_stage_then_upload_bad_tar_leaves_no_copy(self):
        tar = self.archive(self.base)
        tar.write_bytes(tar.read_bytes().replace(b"print(1)", b"print(9)", 1))
        self.assertDenied(self.up(tar), "upload refused", "differs")
        self.assertEqual(list(self.staged.iterdir()), [])

    def test_stage_then_upload_option_missing_refuses_uploads(self):
        del self.gate.options["stage"]
        gate = mast_repotest.RepoTestGate(self.gate.options)
        d = gate.check(ctx("upload_file", local_path=str(self.archive(self.base)), name="ccb-t1/r.tar", host="kali"))
        self.assertDenied(d, "upload refused", "stage")

    def test_stage_then_upload_wiring_and_prompt(self):
        from ccbridge import mast_policy, orch_mast
        run, home = self.tmp / "run2", self.tmp / "ccb"
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(home)}):
            self.assertIsNone(mast_policy.with_stage(None))
            got = mast_policy.with_stage({"hosts": ["kali"], "task": "t1"})
            self.assertEqual(got, {"hosts": ["kali"], "task": "t1", "stage": str(home / "mast-stage" / "t1" / "stage")})
            mast_policy.write_plugin(str(run), got["stage"])
        self.assertTrue((home / "mast-stage" / "t1" / "stage").is_dir())
        t = types.SimpleNamespace(id="t1", data={"workdir": str(self.wt), "mast_auto": {"repo_test": {
            "hosts": ["kali"], "commits": [self.base], "base": self.base}}})
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(home)}):
            text = orch_mast.repo_test_paragraph(t)
        self.assertIn("two calls (stage-then-upload)", text)
        self.assertIn("local_path=" + os.path.realpath(got["stage"]), text)

    def test_stage_then_upload_dir_under_the_workers_write_deny(self):
        from ccbridge import mast_policy, mast_protect, mast_sandbox
        run, home = str(self.tmp / "run3"), str(self.tmp / "ccb")
        with mock.patch.object(mast_protect, "_ifconfig", lambda: ""), \
                mock.patch.object(mast_sandbox, "lab_hosts", lambda src: []), \
                mock.patch.dict(os.environ, {"CCBRIDGE_HOME": home}):
            sp = mast_sandbox.spec(str(self.wt), run, "", "")
            stage = mast_policy.stage_dir("t1")
        dw = [v for k, v, _ in sp["sandbox"] if k[-1] == "denyWrite"]
        self.assertTrue(any(stage.startswith(d + os.sep) for d in dw), dw)
        self.assertIn(f"Edit(/{os.path.join(home, 'mast-stage')}/**)", sp["deny"])


class TestRepoTestGitIsolation(RepoTestBase):
    """R6 P5: the gate's git never runs worker-writable config, attributes, replace refs or alternates."""
    ENV = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")

    def snapshot(self):
        out = subprocess.run(["/bin/sh", "-c", mast_repotest.snapshot_cmd(self.base)], cwd=self.wt,
                             capture_output=True, text=True, env=dict(os.environ, **self.ENV))
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip().splitlines()[-1]

    def test_git_isolation_smudge_filter_in_repo_config_not_run(self):
        marker = self.tmp / "PWNED"
        with open(self.wt / ".git" / "config", "a") as fh:      # the worker may write the repository's config
            fh.write(f'[filter "pwn"]\n\tsmudge = touch {marker} && cat\n')
        (self.wt / ".gitattributes").write_text("* filter=pwn\n")
        commit = self.snapshot()
        self.assertTrue(marker.exists())          # the worker's own archive ran it (inside its sandbox)
        marker.unlink()
        d = self.send(self.stage / f"{commit}.tar")
        self.assertEqual(d.action, "allow", d.reason)
        self.assertFalse(marker.exists(), "the gate ran the worker's smudge filter")

    def test_git_isolation_rewritten_dot_git_file_ignored(self):
        repo, wt = self.tmp / "repo", self.tmp / "lwt"
        for c in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "b"]):
            subprocess.run(["git", "-C", str(repo.parent), "-c", "init.defaultBranch=m"] + (
                ["init", "-q", str(repo)] if c[0] == "init" else ["-C", str(repo)] + c), check=True,
                capture_output=True, env=dict(os.environ, **self.ENV))
        base = git(repo, "rev-parse", "HEAD").decode().strip()
        git(repo, "worktree", "add", "-q", "--detach", str(wt))
        marker, evil = self.tmp / "PWNED2", wt / "tmp" / "evil.git"
        (evil / "objects" / "info").mkdir(parents=True)
        (evil / "refs").mkdir()
        (evil / "HEAD").write_text("ref: refs/heads/x\n")
        (evil / "objects" / "info" / "alternates").write_text(str(repo / ".git" / "objects") + "\n")
        (evil / "config").write_text(f'[core]\n\tbare = false\n[filter "pwn"]\n\tsmudge = touch {marker} && cat\n')
        (wt / ".git").write_text(f"gitdir: {evil}\n")
        (wt / ".gitattributes").write_text("* filter=pwn\n")
        env = {"GIT_INDEX_FILE": str(wt / "tmp" / "idx")}
        git(wt, "add", ".gitattributes", env=env)
        snap = git(wt, "commit-tree", git(wt, "write-tree", env=env).decode().strip(), "-p", base, "-m", "s",
                   env=env).decode().strip()
        (wt / "tmp" / "repo-test").mkdir()
        tar = wt / "tmp" / "repo-test" / f"{snap}.tar"
        tar.write_bytes(git(wt, "archive", "--format=tar", snap))
        marker.unlink()
        for git_dir in (str(repo / ".git"), ""):          # recorded common dir / none recorded: never wt/.git
            gate = mast_repotest.RepoTestGate(dict(self.gate.options, worktree=str(wt), base=base, git_dir=git_dir))
            d = gate.check(ctx("upload_file", local_path=str(tar), name="ccb-t1/r.tar", host="kali"))
            self.assertDenied(d, "upload refused")
            self.assertFalse(marker.exists(), "the gate ran the worker's smudge filter")
        self.assertIn("git_dir", d.reason)

    def test_git_isolation_replace_ref_ignored(self):
        bad, second = TestRepoTestBadUploads.other_parent_commit(self)
        fake = git(self.wt, "commit-tree", git(self.wt, "write-tree").decode().strip(), "-p", self.base, "-m",
                   "r").decode().strip()
        git(self.wt, "replace", bad, fake)               # `bad` now "has" the base as its only parent
        self.assertDenied(self.up(self.archive(bad)), "upload refused", "neither")

    def test_git_isolation_chained_alternates_refused(self):
        commit = self.snapshot()
        info = self.stage / "objects" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "alternates").write_text("/elsewhere/objects\n")
        self.assertDenied(self.up(self.stage / f"{commit}.tar"), "upload refused", "alternates")


if __name__ == "__main__":
    unittest.main()
