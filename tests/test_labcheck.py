# -*- coding: utf-8 -*-
"""labhand not connected is said: doctor's row `labhand` (`ccbridge/labcheck.py`), the refused start of a task / bare job
with `--allow-labhand` and no Mast, the links `refresh-frozen` makes in beacon_home, and the README's install step.
Hermetic: a home, a CLAUDE_CONFIG_DIR, a labhand checkout and a beacon_home of the test's own; no claude is started."""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_linux_doctor  # noqa: E402
from mast_task_bases import MCP, SETTINGS, WHY, WIRES, AutoBase, git  # noqa: E402
from test_refresh_frozen import FrozenBase  # noqa: E402

from ccbridge import labcheck, siblings, tasks  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ("192.0.2.7", "labuser", "KEYTEXT")


def script(path, text="#!/bin/sh\nexit 0\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return str(path)


def register(cdir, **entry):
    """`labhand` in the Claude Code config of `cdir`; no entry: a config without it."""
    Path(cdir).mkdir(parents=True, exist_ok=True)
    (Path(cdir) / ".claude.json").write_text(json.dumps({"mcpServers": {"labhand": entry} if entry else {}}))


class RowBase(unittest.TestCase):
    """A complete machine: checkout with settings and key, its server installed and registered, beacon_home's links."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ccb-labcheck-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.top, self.bhome, self.cdir = self.tmp / "my lab", self.tmp / "bhome", self.tmp / "cdir"
        (self.top / "labhand").mkdir(parents=True)
        (self.top / ".env").write_text("KALI_HOST=192.0.2.7\nKALI_USER=labuser\n")
        (self.top / ".ssh_keys").mkdir()
        (self.top / ".ssh_keys" / "id").write_text("KEYTEXT")
        self.bhome.mkdir()
        for n in labcheck.LINKS:
            (self.bhome / n).symlink_to(self.top / n)
        self.exe = script(self.tmp / "venvs" / "lab" / "bin" / "labhand-mcp")
        register(self.cdir, command=self.exe, args=[], env={"LABHAND_ENV": str(self.top / ".env")})
        for p in (mock.patch.dict(os.environ, {"HOME": str(self.tmp), "CLAUDE_CONFIG_DIR": str(self.cdir),
                                               "CCBRIDGE_HOME": str(self.tmp / "ccb"), "PATH": "/usr/bin:/bin"}),
                  mock.patch.object(siblings, "main_checkout", lambda root=None: None)):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = {"frozen_source": str(self.top), "beacon_home": str(self.bhome)}

    def row(self):
        level, what, detail = labcheck.doctor_row(self.cfg)
        self.assertEqual(what, "labhand")
        self.assertNotIn("\n", detail)
        for s in SECRETS:
            self.assertNotIn(s, detail)
        return level, detail

    def add(self, exe=None):
        env = shlex.quote(f"LABHAND_ENV={self.top}/.env")
        return f"claude mcp add --scope user labhand -e {env} -- {shlex.quote(exe or self.exe)}"

    def warns(self, *texts):
        level, detail = self.row()
        self.assertEqual(level, "WARN", detail)
        for t in texts:
            self.assertIn(t, detail)
        return detail


class TestLabhandRow(RowBase):
    def test_labhand_row_ok_when_complete(self):
        level, detail = self.row()
        self.assertEqual(level, "OK", detail)
        self.assertIn(self.exe, detail)

    def test_labhand_row_not_registered_names_the_exact_command(self):
        register(self.cdir)
        detail = self.warns("no `labhand` MCP server is registered")
        self.assertTrue(detail.endswith("Repair: " + self.add()), detail)
        (self.cdir / ".claude.json").unlink()
        self.warns(self.add())
        (self.cdir / ".claude.json").write_text("{broken")
        self.warns(self.add())

    def test_labhand_row_reads_home_without_claude_config_dir(self):
        del os.environ["CLAUDE_CONFIG_DIR"]
        self.warns("no `labhand` MCP server is registered")
        register(self.tmp, command=self.exe, env={"LABHAND_ENV": str(self.top / ".env")})
        self.assertEqual(self.row()[0], "OK")

    def test_labhand_row_command_missing_or_not_startable(self):
        plain = self.tmp / "plain"
        plain.write_text("x")
        foreign = script(self.tmp / "foreign", "#!/no/such/python3\n")       # an environment from another machine
        for cmd in ("/no/such/labhand-mcp", str(plain), foreign, "no-such-program", "", None, str(self.tmp)):
            register(self.cdir, command=cmd, env={"LABHAND_ENV": str(self.top / ".env")})
            detail = self.warns("command does not exist or cannot be started")
            self.assertTrue(detail.endswith("claude mcp remove --scope user labhand && " + self.add()), detail)

    def test_labhand_row_command_found_on_path(self):
        register(self.cdir, command="sh", args=["-m", "labhand.mcp_server"])
        self.assertEqual(self.row()[0], "OK")            # no LABHAND_ENV: the checkout's .env

    def test_labhand_row_settings_file(self):
        register(self.cdir, command=self.exe, env={"LABHAND_ENV": "/no/labuser@192.0.2.7/.env"})
        self.warns("the settings file the registered server names (LABHAND_ENV) does not exist", self.add())
        register(self.cdir, command=self.exe)
        (self.top / ".env").unlink()
        detail = self.warns(f"{self.top}/.env does not exist", f"write {self.top}/.env", "ccbridge refresh-frozen")
        self.assertNotIn("claude mcp", detail)           # the registration is right
        (self.top / ".env.example").write_text("")
        self.warns(f"cp '{self.top}/.env.example' '{self.top}/.env'")

    def test_labhand_row_ok_with_working_files_outside_the_checkout(self):
        for n in labcheck.LINKS:
            (self.top / n).rename(self.tmp / ("moved" + n))
            (self.bhome / n).unlink()
            (self.bhome / n).symlink_to(self.tmp / ("moved" + n))
        register(self.cdir, command=self.exe, env={"LABHAND_ENV": str(self.tmp / "moved.env")})
        self.assertEqual(self.row()[0], "OK", self.row()[1])

    def test_labhand_row_beacon_home_links(self):
        (self.bhome / ".env").unlink()
        detail = self.warns(f"{self.bhome} has no working .env:"[:-1])
        self.assertTrue(detail.endswith("Repair: ccbridge refresh-frozen"), detail)
        (self.bhome / ".ssh_keys").unlink()
        (self.bhome / ".ssh_keys").symlink_to(self.tmp / "gone")
        self.warns("no working .env / .ssh_keys")
        self.cfg["beacon_home"] = str(self.tmp / "none")
        self.warns(f"mkdir -p {self.tmp}/none && ccbridge refresh-frozen")

    def test_labhand_row_keys_missing(self):
        (self.top / ".ssh_keys" / "id").unlink()
        (self.top / ".ssh_keys").rmdir()
        self.warns(f"mkdir -m 700 '{self.top}/.ssh_keys'", "ccbridge refresh-frozen")

    def test_labhand_repair_of_several_steps_is_a_command_line(self):
        calls = self.tmp / "calls"
        fake = self.tmp / "fake"
        for name in ("claude", "ccbridge"):
            script(fake / name, f'#!/bin/sh\necho "{name} $1 $2" >> {shlex.quote(str(calls))}\n')
        register(self.cdir, command="/no/such/labhand-mcp")
        for n in labcheck.LINKS:
            (self.bhome / n).unlink()
        (self.top / ".env").rename(self.top / ".env.example")
        (self.top / ".ssh_keys" / "id").unlink()
        (self.top / ".ssh_keys").rmdir()
        said, line = self.warns().split(" Repair: ")
        self.assertIn(f"fill in the lab's hosts in {self.top}/.env", said)
        self.assertIn(f"put the lab's SSH key into {self.top}/.ssh_keys", said)
        p = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, cwd=self.tmp,
                           env={**os.environ, "PATH": f"{fake}:/usr/bin:/bin"})
        self.assertEqual((p.returncode, p.stderr), (0, ""), line)
        self.assertEqual(calls.read_text().splitlines(), ["claude mcp remove", "claude mcp add",
                                                          "ccbridge refresh-frozen "])
        self.assertTrue((self.top / ".env").is_file() and (self.top / ".ssh_keys").is_dir())

    def test_labhand_repair_what_is_no_command_stays_outside_it(self):
        (self.top / ".env").unlink()
        said, line = self.warns().split(" Repair: ")
        self.assertIn(f"write {self.top}/.env", said)
        self.assertEqual(line, "ccbridge refresh-frozen")
        (self.bhome / ".env").unlink()
        (self.bhome / ".env").write_text("X=1\n")       # a working one of its own: only the writing by hand is left
        self.assertNotIn("Repair", self.warns(f"write {self.top}/.env"))

    def test_labhand_row_no_checkout_is_info(self):
        self.cfg["frozen_source"] = str(self.tmp / "nothing")
        self.assertEqual(self.row()[0], "INFO")
        register(self.cdir)
        self.assertEqual(self.row()[0], "INFO")

    def test_labhand_command_without_an_installed_server_makes_the_environment(self):
        register(self.cdir)
        Path(self.exe).unlink()
        own = script(self.top / ".venv" / "bin" / "labhand-mcp")
        self.warns(self.add(own))
        script(Path(own), "#!/no/such/python3\n")
        self.warns(f"python3 -m venv {self.tmp}/venvs/lab && {self.tmp}/venvs/lab/bin/pip install -e "
                   f"'{self.top}[mcp]' && " + self.add())

    def test_labhand_row_starts_nothing(self):
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("started")), \
                mock.patch.object(os, "system", side_effect=AssertionError("started")), \
                mock.patch("socket.socket", side_effect=AssertionError("connected")):
            self.assertEqual(self.row()[0], "OK")
            register(self.cdir)
            self.assertEqual(self.row()[0], "WARN")


class TestDoctorShowsLabhand(test_linux_doctor.Base):
    def test_labhand_row_in_doctor(self):
        self.assertEqual(self.doctor()[1]["labhand"][0], "INFO")
        (self.tmp / "labhand" / "labhand").mkdir(parents=True)
        self.assertEqual(self.doctor()[1]["labhand"][0], "WARN")


class TestDoctorShowsLabhandMac(TestDoctorShowsLabhand):
    platform = "darwin"


class TestStartNeedsLabhand(AutoBase):
    OUT = ("--allow-labhand", "--no-mast", "--why", WHY)

    def setUp(self):
        super().setUp()
        self.cdir = self.tmp / "cdir"
        register(self.cdir)
        self.env["CLAUDE_CONFIG_DIR"] = str(self.cdir)

    def assert_refused(self, p):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("no `labhand` MCP server is registered", p.stderr)
        self.assertIn("claude mcp add --scope user labhand -e ", p.stderr)

    def test_labhand_start_refused_when_not_registered(self):
        before = self.state()
        self.assert_refused(self.task(*self.OUT, check=False)[1])
        self.assert_refused(self.beacon_job(*self.OUT, check=False)[1])
        self.assertEqual(self.state(), before)          # nothing was created
        self.assertEqual(self.setups(), [])

    def test_labhand_start_runs_when_registered(self):
        register(self.cdir, command="/bin/true")
        t, p = self.task(*self.OUT)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.wait_job(t)
        register(self.cdir)                             # gone since: the task's next job is refused too
        n = len(self.setups())
        p = self.cc("task", "continue", t.id, "--note", "go on", check=False)
        self.assert_refused(p)
        self.assertEqual(len(tasks.resolve(t.id).data["jobs"]), 1)
        self.assertEqual(len(self.setups()), n)

    def test_labhand_start_runs_with_the_projects_own_server(self):
        repo = self.dir()
        git(repo, "init", "-q")
        (repo / MCP).write_text(json.dumps({"mcpServers": {"labhand": {"command": "/bin/true"}}}))
        git(repo, "add", MCP)
        git(repo, "commit", "-qm", "base")
        job = ("beacon", "--cwd", str(repo), "--checklist", str(self.ck), "--no-window", *self.OUT)
        new = ("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck), *self.OUT)
        before = self.state()
        self.assert_refused(self.cc(*job, check=False))                         # there, but not enabled
        (repo / SETTINGS).parent.mkdir()
        (repo / SETTINGS).write_text(json.dumps({"enabledMcpjsonServers": ["labhand"]}))
        self.assert_refused(self.cc(*new, "--worktree", "yes", check=False))    # a worktree gets no local settings
        self.assertEqual(self.state(), before)                                  # nothing was created
        p = self.cc(*new, "--worktree", "no", check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.wait_job(tasks.all_tasks()[0])
        p = self.cc(*job, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_labhand_start_in_a_worktree_with_a_server_the_user_enabled(self):
        repo, home = self.dir(), self.tmp / "userhome"
        self.env["HOME"] = str(home)
        user = home / SETTINGS.replace(".local", "")
        user.parent.mkdir(parents=True)
        named = {"enabledMcpjsonServers": ["labhand"]}
        user.write_text(json.dumps(named))
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "empty")
        (repo / MCP).write_text(json.dumps({"mcpServers": {"labhand": {"command": "/bin/true"}}}))
        new = ("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck),
               "--worktree", "yes", *self.OUT)
        before = self.state()
        self.assert_refused(self.cc(*new, check=False))         # the MCP file is not committed: no worktree has it
        git(repo, "add", MCP)
        git(repo, "commit", "-qm", "mcp")
        self.assert_refused(self.cc(*new, "--base", "HEAD~1", check=False))     # nor one from an older commit
        user.write_text("{}")
        (self.cdir / ".claude.json").write_text(json.dumps({"projects": {os.path.realpath(repo): named}}))
        self.assert_refused(self.cc(*new, check=False))         # enabled for the checkout's own folder only
        self.assertEqual(self.state(), before)                  # nothing was created
        for on in (named, {"enableAllProjectMcpServers": True}):
            user.write_text(json.dumps(on))
            seen = {t.id for t in tasks.all_tasks()}
            p = self.cc(*new, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            t, = [t for t in tasks.all_tasks() if t.id not in seen]
            self.assertTrue(t.data["worktree"])
            self.wait_job(t)

    def test_labhand_start_in_a_worktree_with_a_linked_server(self):
        home = self.tmp / "userhome"
        self.env["HOME"] = str(home)
        user, shared = home / SETTINGS.replace(".local", ""), SETTINGS.replace(".local", "")
        user.parent.mkdir(parents=True)
        files = {MCP: {"mcpServers": {"labhand": {"command": "/bin/true"}}},
                 SETTINGS: {"enabledMcpjsonServers": ["labhand"]}, shared: {}}
        named = json.dumps(files[SETTINGS])

        def new(committed, staged=(), links=(), users="{}"):
            """`task new` in a fresh repo that holds every file, only `committed` ones in its commit."""
            user.write_text(users)
            repo = self.dir()
            git(repo, "init", "-q")
            (repo / SETTINGS).parent.mkdir()
            for name in (*committed, *staged, MCP, SETTINGS):
                (repo / name).write_text(json.dumps(files[name]))
            git(repo, "commit", "-q", "--allow-empty", "-m", "empty")
            if committed:
                git(repo, "add", "-f", *committed)
                git(repo, "commit", "-qm", "base")
            if staged:
                git(repo, "add", "-f", *staged)
            return self.cc("task", "new", "--repo", str(repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                           "--worktree", "yes", *self.OUT, *[a for x in links for a in ("--link", x)], check=False)

        before = self.state()
        for kw in ({"committed": (), "links": (SETTINGS,), "users": named},     # the server itself is not linked
                   {"committed": (MCP, shared)},                                # nothing linked, nothing enabled
                   {"committed": (), "staged": (MCP,), "links": (MCP,), "users": named},    # tracked: never linked
                   {"committed": (MCP, shared), "links": (".claude",)}):        # the worktree has its own folder
            with self.subTest(refused=kw):
                self.assert_refused(new(**kw))
        self.assertEqual(self.state(), before)                  # nothing was created
        for kw in ({"committed": (), "links": (MCP,), "users": named},          # the server
                   {"committed": (MCP, shared), "links": (SETTINGS,)},          # what enables it
                   {"committed": (MCP,), "links": (".claude",)},                # the folder of that
                   {"committed": (), "links": (MCP, ".claude")}):
            with self.subTest(started=kw):
                seen = {t.id for t in tasks.all_tasks()}
                p = new(**kw)
                self.assertEqual(p.returncode, 0, p.stderr)
                t, = [t for t in tasks.all_tasks() if t.id not in seen]
                self.assertEqual(sorted(t.data["linked"]), sorted(kw["links"]))
                self.wait_job(t)

    @WIRES
    def test_labhand_start_with_mast_or_without_the_lab_is_unchanged(self):
        for more in (("--allow-labhand",), ("--allow-labhand", "--mast", str(self.policy))):
            t, p = self.task(*more)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(t.data.get("mast"))
            self.wait_job(t)

    def test_labhand_not_asked_for_is_unchanged(self):
        t, p = self.task()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(t.data.get("mast"))
        self.wait_job(t)


class TestFrozenLinks(FrozenBase):
    def setUp(self):
        super().setUp()
        (self.src / ".env").write_text("X=1\n")
        (self.src / ".ssh_keys").mkdir()
        self.links = [self.dst / n for n in labcheck.LINKS]

    def assert_linked(self, *links):
        for ln in links:
            self.assertEqual(os.readlink(ln), os.path.join(os.path.realpath(self.src), ln.name))

    def test_frozen_links_made_when_missing(self):
        p = self.refresh("--dry-run")
        self.assertIn(f"would link {self.links[0]} -> ", p.stdout)
        self.assertFalse(any(os.path.lexists(x) for x in self.links))
        p = self.refresh(check=True)
        self.assertIn(f"linked {self.links[0]} -> ", p.stdout)
        self.assert_linked(*self.links)
        self.assertNotIn("linked ", self.refresh(check=True).stdout)

    def test_frozen_links_dead_ones_replaced_working_ones_kept(self):
        other = self.tmp / "other.env"
        other.write_text("Y=1\n")
        self.links[0].symlink_to(other)
        self.links[1].symlink_to(self.tmp / "gone")
        self.refresh(check=True)
        self.assertEqual(os.readlink(self.links[0]), str(other))
        self.assert_linked(self.links[1])

    def test_frozen_links_real_file_or_folder_is_named_never_replaced(self):
        self.links[0].write_text("mine\n")
        self.links[1].mkdir()
        (self.links[1] / "id").write_text("k")
        p = self.refresh(check=True)
        self.assertIn(f"{self.links[0]} is a real file, not a link: left as it is", p.stdout)
        self.assertIn(f"{self.links[1]} is a real folder, not a link: left as it is", p.stdout)
        self.assertEqual(self.links[0].read_text(), "mine\n")
        self.assertEqual((self.links[1] / "id").read_text(), "k")

    def test_frozen_links_source_without_them(self):
        (self.src / ".env").unlink()
        p = self.refresh(check=True)
        self.assertIn(f"{self.links[0]} not linked: ", p.stdout)
        self.assertFalse(os.path.lexists(self.links[0]))
        self.assert_linked(self.links[1])

    def test_frozen_links_untouched_by_a_refused_copy(self):
        self.assertEqual(self.refresh(extra_env={"CLAUDECODE": "1"}).returncode, 2)
        self.assertFalse(any(os.path.lexists(x) for x in self.links))


class TestReadme(unittest.TestCase):
    def test_labhand_readme_registration_and_libvirt(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        install = text[text.index("5. beacon's copy"):text.index("7. Check, then install and open the app")]
        self.assertIn('claude mcp add --scope user labhand -e LABHAND_ENV="$HOME/labhand/.env" -- '
                      '"$HOME/venvs/lab/bin/labhand-mcp"', install)
        self.assertIn("ccbridge refresh-frozen", install.split("claude mcp add")[1])
        holds = text[text.index("- **Exclusive lab resources.**"):][:2500]
        self.assertIn("libvirt domains on a Linux", holds)
        self.assertIn("UTM machines on a Mac", holds)


if __name__ == "__main__":
    unittest.main()
