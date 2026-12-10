# -*- coding: utf-8 -*-
"""`--mast [POLICY]`: a task's (or a bare beacon job's) lab tools go through the Mast gateway. The project's MCP
config gets a `mast` server (`<mast bin> serve --config <run>/mast/policy.toml`), the settings enable it, allow
`mcp__mast` and deny the direct `mcp__labhand`; setup-project runs without --allow-labhand. Off without --mast;
teardown removes exactly what was added (byte for byte, permission bits kept)."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import tomllib  # noqa: F401
    TOMLLIB = True
except ImportError:     # macOS /usr/bin/python3 (3.9): the policy copy cannot be checked, these skip
    TOMLLIB = False
WIRES = unittest.skipUnless(TOMLLIB, "the --mast wiring checks its policy copy with tomllib (Python 3.11+)")
from test_resources import ResBase  # noqa: E402

from ccbridge import config, jobs, mast, tasks  # noqa: E402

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


def fake_mast(d):
    p = Path(d) / "mast"
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(0o755)
    return str(p)


class MastTaskBase(ResBase):
    LAB_OPT_OUT = False     # these tests choose --mast / --no-mast themselves

    def setUp(self):
        super().setUp()
        self.policy = self.tmp / "policy.toml"
        self.policy.write_text(POLICY)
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


class TestMastWiringTask(MastTaskBase):
    @WIRES
    def test_mast_wiring_task_routes_lab_tools_through_mast(self):
        t, p = self.task("--allow-labhand", "--mast", str(self.policy))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("lab tools through Mast", p.stdout)
        [argv] = self.setups()
        self.assertNotIn("--allow-labhand", argv)          # setup does not pre-approve the direct tools
        t = tasks.resolve(t.id)
        wd, run = t.data["workdir"], t.data["beacon_run"]
        mcp, st = self.files(wd)
        copy = os.path.join(run, "mast", "policy.toml")
        self.assertEqual(mcp["mcpServers"]["mast"],
                         {"type": "stdio", "command": self.mast_bin, "args": ["serve", "--config", copy], "env": {}})
        self.assertNotIn("labhand", mcp["mcpServers"])     # the only lab server is mast
        self.assertIn("mast", st["enabledMcpjsonServers"])
        self.assertIn("mcp__mast", st["permissions"]["allow"])
        self.assertIn("mcp__labhand", st["permissions"]["deny"])
        text = Path(copy).read_text()
        adir = os.path.join(run, "mast", "audit")
        self.assertIn(f'path = {json.dumps(os.path.join(adir, "{session}.jsonl"))}', text)
        self.assertIn(f'path = {json.dumps(os.path.join(adir, "{session}.taint"))}', text)
        self.assertNotIn("~/.mast/audit", text)
        self.assertTrue(os.path.isdir(adir))
        self.assertEqual(t.data["mast"], {"policy": str(self.policy), "bin": self.mast_bin,
                                          "source_sha256": mast.sha256(str(self.policy))})   # pol-rev5 F3
        self.assertEqual(t.data["mast_dir"], os.path.join(run, "mast"))
        show = self.cc("task", "show", t.id).stdout
        self.assertIn(f"labhand through Mast (policy {self.policy}", show)
        self.assertIn(" · mast", self.cc("board").stdout)
        self.wait_job(t)

    def test_mast_wiring_absent_without_flag(self):
        t, _ = self.task("--allow-labhand", "--no-mast", "--why", "the test checks the direct lab wiring")       # Mast is on by itself otherwise (mast_auto)
        [argv] = self.setups()
        self.assertIn("--allow-labhand", argv)
        mcp, st = self.files(t.data["workdir"])
        self.assertNotIn("mast", mcp["mcpServers"])
        self.assertFalse((Path(t.data["workdir"]) / SETTINGS).exists())
        self.assertIsNone(tasks.resolve(t.id).data.get("mast"))
        show = self.cc("task", "show", t.id).stdout
        self.assertNotIn("labhand through Mast", show)
        self.assertIn("mast off: --no-mast, why: the test checks the direct lab wiring", show)
        self.wait_job(t)

    @WIRES
    def test_mast_wiring_default_policy_from_config(self):
        self.cc("config", f"mast_policy={self.policy}")
        t, _ = self.task("--allow-labhand", "--mast")
        self.assertEqual(tasks.resolve(t.id).data["mast"]["policy"], str(self.policy))
        self.wait_job(t)

    def test_mast_wiring_refusals_create_nothing(self):
        n = len(tasks.all_tasks())
        for more, why in ((("--mast", str(self.policy)), "--mast needs --allow-labhand"),
                          (("--allow-labhand", "--mast", str(self.tmp / "nope.toml")), "no policy file")):
            p = self.task(*more, check=False)[1]
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn(why, p.stderr)
        bad = self.tmp / "nolab.toml"
        bad.write_text('mode = "envelope"\n[upstreams.other]\ncommand = "x"\n')
        p = self.task("--allow-labhand", "--mast", str(bad), check=False)[1]
        self.assertIn("no [upstreams.labhand]", p.stderr)
        p = self.task("--allow-labhand", "--mast", str(self.policy), env={"CCBRIDGE_MAST_BIN": str(self.tmp / "none")},
                      check=False)[1]
        self.assertIn("is not an executable file", p.stderr)
        self.assertEqual(len(tasks.all_tasks()), n)

    @WIRES
    def test_mast_wiring_teardown_on_finish_removes_exactly_it(self):
        t, _ = self.task("--allow-labhand", "--mast", str(self.policy))
        self.wait_job(t)
        wd = Path(t.data["workdir"])
        self.cc("task", "finish", t.id, "--no-commit", check=False)
        t = tasks.resolve(t.id)
        self.assertFalse((wd / SETTINGS).exists())        # ccbridge created it: removed
        self.assertFalse((wd / MCP).exists())             # the fake beacon's teardown removed the rest
        self.assertIsNone(t.data.get("mast_wiring"))

    @WIRES
    def test_mast_wiring_bare_beacon_job(self):
        d = self.dir()
        p = self.cc("beacon", "--cwd", str(d), "--checklist", str(self.ck), "--allow-labhand", "--mast",
                    str(self.policy), "--no-window")
        self.assertIn("mast: mast serve --config", p.stdout)
        [argv] = self.setups()
        self.assertNotIn("--allow-labhand", argv)
        mcp, st = self.files(d)
        self.assertEqual(set(mcp["mcpServers"]), {"beacon", "mast"})
        self.assertIn("mcp__labhand", st["permissions"]["deny"])
        job = jobs.resolve()
        self.assertEqual(job.meta["mast"]["policy"], str(self.policy))
        self.assertTrue(job.meta["mast_wiring"]["parts"])
        self.cc("wait", job.id, "--timeout", "120", "--interval", "0.1", check=False)
        p = self.cc("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), "--mast", "--no-window",
                    check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--mast needs --allow-labhand", p.stderr)


class TestLinkMast(MastTaskBase):
    def new(self, *more, fail=False):
        """A task on a fresh git repo with an ignored `outdata/` and `.env` (a default worktree link). -> stdout;
        `fail`: its setup-project fails, so the first start does -> the finished process."""
        repo = self.dir()
        (repo / "outdata").mkdir()
        (repo / ".env").write_text("x\n")
        (repo / ".gitignore").write_text("outdata\n.env\n")
        for argv in (["init", "-q"], ["add", ".gitignore"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]):
            subprocess.run(["git", *argv], cwd=repo, check=True, env=self.env)
        before = {t.id for t in tasks.all_tasks()}
        p = self.cc("task", "new", "--repo", str(repo), "--worktree", "yes", "--spec", str(self.spec),
                    "--checklist", str(self.ck), "--allow-labhand", *more, check=not fail,
                    extra_env={"FAKE_BEACON_SETUP_FAIL": "1"} if fail else None)
        [t] = [t for t in tasks.all_tasks() if t.id not in before]
        if fail:
            return p
        self.wait_job(t)
        return p.stdout

    def test_link_mast_warning_survives_failed_start(self):
        p = self.new("--mast", str(self.policy), "--link", "outdata", fail=True)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("setup-project", p.stderr)
        self.assertIn("WARNING: --mast with --link: read-only for the worker: outdata (", p.stderr)

    @WIRES
    def test_link_mast_warning(self):
        out = self.new("--mast", str(self.policy), "--link", "outdata", "--link", "missing")
        [warn] = [x for x in out.splitlines() if x.startswith("WARNING: --mast with --link")]
        self.assertIn("read-only for the worker: outdata (", warn)     # not .env (no --link), not `missing`
        self.assertIn("git-ignored directory inside the worktree", warn)
        self.assertIn("before `task finish`", warn)

    @WIRES
    def test_link_mast_no_warning_with_one_flag(self):
        for more in (("--link", "outdata", "--no-mast", "--why", "the test checks the direct lab wiring"), ("--mast", str(self.policy))):   # no Mast: opted out (mast_auto)
            out = self.new(*more)
            self.assertIn("linked ", out)
            self.assertNotIn("WARNING: --mast with --link", out)


class TestMastWiringUnit(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        (self.d / ".claude").mkdir()
        self.entry = mast.server_entry("/x/mast", "/run/mast/policy.toml")
        self.saved = []

    def apply(self, rec=None):
        return mast.apply(str(self.d), self.entry, rec, self.saved.append)

    def test_mast_wiring_strip_restores_bytes_and_modes(self):
        mcp_raw = '{\n    "mcpServers": {"beacon": {"command": "b"}}\n}'        # no final newline, 4-space indent
        st_raw = '{"permissions": {"allow": ["mcp__beacon", "mcp__labhand"], "deny": ["Edit(x)"]}}\n'
        (self.d / MCP).write_text(mcp_raw)
        (self.d / SETTINGS).write_text(st_raw)
        os.chmod(self.d / SETTINGS, 0o600)
        rec, lines = self.apply()
        self.assertEqual(self.saved, [rec])                          # saved before the files were written
        st = json.loads((self.d / SETTINGS).read_text())
        self.assertEqual(st["permissions"]["deny"], ["Edit(x)", "mcp__labhand"] + list(mast.BYPASS))
        self.assertEqual(st["enabledMcpjsonServers"], ["mast"])
        self.assertEqual(stat.S_IMODE(os.stat(self.d / SETTINGS).st_mode), 0o600)
        again, more = self.apply(rec)                                 # idempotent: nothing new
        self.assertEqual((again, more), (rec, []))
        mast.strip(str(self.d), rec)
        self.assertEqual((self.d / MCP).read_text(), mcp_raw)
        self.assertEqual((self.d / SETTINGS).read_text(), st_raw)
        self.assertEqual(stat.S_IMODE(os.stat(self.d / SETTINGS).st_mode), 0o600)

    def test_mast_wiring_strip_keeps_what_others_added(self):
        (self.d / MCP).write_text('{"mcpServers": {"beacon": {}}}')
        rec, _ = self.apply()
        st = json.loads((self.d / SETTINGS).read_text())
        st["permissions"]["allow"].append("Bash(ls)")                 # the user's own rule, added during the run
        (self.d / SETTINGS).write_text(json.dumps(st))
        mcp = json.loads((self.d / MCP).read_text())
        mcp["mcpServers"]["mast"]["args"].append("--redact-file")      # changed by hand: kept and named
        (self.d / MCP).write_text(json.dumps(mcp))
        lines = mast.strip(str(self.d), rec)
        self.assertEqual(json.loads((self.d / SETTINGS).read_text()), {"permissions": {"allow": ["Bash(ls)"]}})
        self.assertIn("mast", json.loads((self.d / MCP).read_text())["mcpServers"])
        self.assertTrue(any("kept mcpServers.mast" in x for x in lines), lines)

    def test_mast_wiring_never_records_preexisting_parts(self):
        (self.d / MCP).write_text(json.dumps({"mcpServers": {"mast": self.entry}}))
        (self.d / SETTINGS).write_text(json.dumps({"permissions": {"deny": ["mcp__labhand"]}}))
        rec, _ = self.apply()
        self.assertEqual({(p["file"], tuple(p["keys"])) for p in rec["parts"]},
                         {(SETTINGS, ("enabledMcpjsonServers",)), (SETTINGS, ("permissions", "allow")),
                          (SETTINGS, ("permissions", "deny"))})
        self.assertNotIn("mcp__labhand", [p["value"] for p in rec["parts"]])
        mast.strip(str(self.d), rec)
        self.assertEqual(json.loads((self.d / MCP).read_text()), {"mcpServers": {"mast": self.entry}})
        self.assertEqual(json.loads((self.d / SETTINGS).read_text()), {"permissions": {"deny": ["mcp__labhand"]}})

    def test_mast_bypass_ssh_and_labhand_paths_denied_and_stripped_exactly(self):
        mine = ["Bash(ssh:*)", "Read(~/labhand/**)"]                  # the user already had these two
        (self.d / SETTINGS).write_text(json.dumps({"permissions": {"deny": list(mine)}}))
        rec, _ = self.apply()
        deny = json.loads((self.d / SETTINGS).read_text())["permissions"]["deny"]
        for rule in ("Bash(ssh:*)", "Bash(scp:*)", "Bash(sftp:*)", "Bash(rsync:*)", "Bash(*ssh_keys*)",
                     "Read(~/labhand/**)", "Read(~/labhand/.ssh_keys/**)", "Edit(~/labhand/**)", "mcp__labhand"):
            self.assertEqual(deny.count(rule), 1, (rule, deny))
        recorded = {p["value"] for p in rec["parts"] if p["keys"] == ["permissions", "deny"]}
        self.assertEqual(recorded, set(mast.BYPASS) - set(mine) | {"mcp__labhand"})
        mast.strip(str(self.d), rec)
        self.assertEqual(json.loads((self.d / SETTINGS).read_text()), {"permissions": {"deny": mine}})

    def test_mast_wiring_refuses_a_foreign_mast_server(self):
        (self.d / MCP).write_text(json.dumps({"mcpServers": {"mast": {"command": "elsewhere"}}}))
        with self.assertRaises(mast.MastError):
            self.apply()
        self.assertEqual(self.saved, [])
        self.assertFalse((self.d / SETTINGS).exists())

    @WIRES
    def test_mast_wiring_policy_copy_paths(self):
        paths = {"audit": "/r/a/{session}.jsonl", "taint": "/r/a/{session}.taint"}
        out = mast.derive_policy(POLICY, paths)
        self.assertEqual(out.count("path = "), 2)
        self.assertLess(out.index('"/r/a/{session}.taint"'), out.index("[upstreams.labhand]"))
        mast._checked(POLICY, out, paths)
        # no [audit] / [taint] tables, no final newline: appended
        out = mast.derive_policy('mode = "envelope"', paths)
        self.assertTrue(out.startswith('mode = "envelope"\n'))
        self.assertIn('[audit]\npath = "/r/a/{session}.jsonl"\n', out)
        mast._checked('mode = "envelope"', out, paths)
        with self.assertRaises(mast.MastError):
            mast.derive_policy('audit.path = "/elsewhere"\n', paths)
        with self.assertRaises(mast.MastError):
            mast.derive_policy('audit = {path = "/elsewhere"}\n', paths)

    def test_mast_wiring_find_bin(self):
        self.assertEqual(mast.find_bin({"mast_bin": "/opt/m/mast"}), "/opt/m/mast")
        self.assertTrue(mast.find_bin({"mast_bin": ""}))
        self.assertEqual(config.DEFAULTS["mast_policy"], "~/mast/examples/policy-labhand.toml")


if __name__ == "__main__":
    unittest.main()
