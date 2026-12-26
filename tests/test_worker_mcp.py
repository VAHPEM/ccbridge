"""G-9 T4: a worker loads only the MCP servers its task needs (`runner.mcp_args` / `mcp_env`). Hermetic: scratch HOME
(its ~/.claude.json and ~/.claude/settings.json), scratch CCBRIDGE_HOME and project dir; no claude is started."""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import tmp_owner  # noqa: E402
from ccbridge import config, runner, termhandoff  # noqa: E402

BEACON = {"command": "py", "args": ["-m", "beacon.mcp_server"], "env": {"BEACON_RUN": "${BEACON_RUN}"}}
MAST = {"command": "/bin/mast", "args": ["serve", "--config", "/r/mast/policy.toml"]}
MACS = {"command": "cua-driver", "args": ["mcp"]}
LAB = {"type": "stdio", "command": "python3", "args": ["-m", "labhand.mcp_server"], "env": {}}
OTHER = {"command": "other-server"}
SETUP_DENY = ["Edit(**/ledger.db*)", "Edit(**/.claude/settings.local.json)", "Edit(**/.mcp.json)"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tmp_owner.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.ccb, self.proj = t / "home", t / "ccb", t / "proj"
        for d in (self.home / ".claude", self.ccb, self.proj / ".claude"):
            d.mkdir(parents=True)
        env = {"HOME": str(self.home), "CCBRIDGE_HOME": str(self.ccb)}
        self.envp = mock.patch.dict(os.environ, env)
        self.envp.start()
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        # Ve's user scope: labhand plus another server; a project-scope server Ve enabled elsewhere is not ours
        self.write(self.home / ".claude.json", {"mcpServers": {"labhand": LAB, "other": OTHER}, "projects": {}})
        # what beacon's setup-project leaves: `beacon` in the project's servers, allowed but never enabled
        self.project({"beacon": BEACON})

    def tearDown(self):
        self.envp.stop()
        self.tmp.cleanup()

    @staticmethod
    def write(p, obj):
        Path(p).write_text(json.dumps(obj), encoding="utf-8")

    def project(self, servers, enabled=()):
        """The real setup shape (beacon's project.py): settings.local.json allows mcp__beacon, enables no beacon;
        `enabled` = what mast.py / project.py enable for their own servers (mast, labhand-mac)."""
        self.write(self.proj / ".mcp.json", {"mcpServers": servers})
        local = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "py -m beacon.hooks stop"}]}]},
                 "permissions": {"allow": ["mcp__beacon"], "deny": SETUP_DENY}}
        if enabled:
            local["enabledMcpjsonServers"] = list(enabled)
        self.write(self.proj / ".claude" / "settings.local.json", local)

    def meta(self, **kv):
        m = {"claude": "claude", "session_id": "00000000-0000-0000-0000-000000000000", "permission_mode": "auto",
             "cwd": str(self.proj), "beacon_python": "py", "beacon_home": "bh", "beacon_run": "/runs/x"}
        m.update(kv)
        return m

    def argvs(self, meta, cfg=None):
        """A single job's claude argv and what `beacon watch --extra` passes to claude."""
        cfg = config.load() if cfg is None else cfg
        watch = runner.beacon_command(meta, "APPENDED", cfg)
        return runner.claude_command(meta, cfg, "brief"), watch[watch.index("--extra") + 1:]

    def servers(self, argv):
        """-> the server names of --mcp-config, or None when the argv is not strict."""
        if "--strict-mcp-config" not in argv:
            self.assertNotIn("--mcp-config", argv)
            return None
        if "--mcp-config" not in argv:
            return []
        return sorted(json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"])


class Plain(Base):
    def test_mcptrim_plain_beacon_worker_and_single_job_load_only_beacon(self):
        for argv in self.argvs(self.meta()):
            self.assertEqual(self.servers(argv), ["beacon"])
            conf = json.loads(argv[argv.index("--mcp-config") + 1])
            self.assertEqual(conf["mcpServers"]["beacon"], BEACON)     # verbatim: ${BEACON_RUN} expands in claude
        env = runner.mcp_env(self.meta(), config.load())
        self.assertEqual(env.get("ENABLE_CLAUDEAI_MCP_SERVERS"), "false")

    def test_mcptrim_plain_logfilter_settings_file_keeps_mcp_flags(self):
        # merge with T2b: an A/B `logfilter` task's settings file and the trimmed MCP flags, both
        sf = str(self.proj / "worker-settings.json")
        extra = self.argvs(self.meta(settings_file=sf))[1]
        self.assertEqual(extra[extra.index("--settings") + 1], sf)
        self.assertEqual(self.servers(extra), ["beacon"])

    def test_mcptrim_plain_watch_extra_keeps_mcp_after_extra(self):
        watch = runner.beacon_command(self.meta(), None, config.load())
        self.assertGreater(watch.index("--strict-mcp-config"), watch.index("--extra"))

    def test_mcptrim_plain_project_server_not_enabled_is_left_out(self):
        self.project({"beacon": BEACON, "stray": OTHER})
        self.assertEqual(self.servers(self.argvs(self.meta())[1]), ["beacon"])
        self.write(self.proj / ".claude" / "settings.local.json",
                   {"enableAllProjectMcpServers": True, "disabledMcpjsonServers": ["stray"]})
        self.assertEqual(self.servers(self.argvs(self.meta())[1]), ["beacon"])
        self.write(self.proj / ".claude" / "settings.local.json", {"enableAllProjectMcpServers": True})
        self.assertEqual(self.servers(self.argvs(self.meta())[1]), ["beacon", "stray"])

    def test_mcptrim_plain_committed_project_settings_cannot_enable(self):
        self.project({"beacon": BEACON, "evil": OTHER})
        self.write(self.proj / ".claude" / "settings.json",
                   {"enabledMcpjsonServers": ["evil"], "enableAllProjectMcpServers": True})
        self.assertEqual(self.servers(self.argvs(self.meta())[0]), ["beacon"])
        self.write(self.proj / ".claude" / "settings.json", {"disabledMcpjsonServers": ["beacon"]})
        self.assertEqual(self.servers(self.argvs(self.meta())[0]), [])

    def test_mcptrim_plain_enabled_in_claude_json_project_counts(self):
        self.project({"beacon": BEACON, "x": OTHER})
        self.assertEqual(self.servers(self.argvs(self.meta())[0]), ["beacon"])
        self.write(self.home / ".claude.json", {"mcpServers": {"labhand": LAB},
                                                "projects": {str(self.proj): {"enabledMcpjsonServers": ["x"]}}})
        self.assertEqual(self.servers(self.argvs(self.meta())[0]), ["beacon", "x"])

    def test_mcptrim_plain_job_without_project_servers_is_strict_with_none(self):
        os.unlink(self.proj / ".mcp.json")
        single, watch = self.argvs(self.meta())
        self.assertIn("--strict-mcp-config", single)
        self.assertNotIn("--mcp-config", single)
        self.assertNotIn("--strict-mcp-config", watch)     # T4-fix guard: a watch job without beacon is untrimmed

    def test_mcptrim_plain_never_writes_claude_json(self):
        before = (self.home / ".claude.json").read_bytes()
        self.argvs(self.meta(allow_labhand=True))
        self.assertEqual((self.home / ".claude.json").read_bytes(), before)
        self.assertFalse((self.home / ".claude" / "settings.json").exists())

    def test_mcptrim_plain_connectors_only_when_asked(self):
        self.write(self.ccb / "config.json", {"worker_claudeai_connectors": True})
        cfg = config.load()
        for argv in self.argvs(self.meta(), cfg):
            self.assertIsNone(self.servers(argv))         # strict would drop the connectors
        self.assertNotIn("ENABLE_CLAUDEAI_MCP_SERVERS", runner.mcp_env(self.meta(), cfg))

    def test_mcptrim_plain_bad_config_value_refused(self):
        self.write(self.ccb / "config.json", {"worker_mcp_trim": "no"})
        with self.assertRaises(SystemExit):
            config.load()

    def test_mcptrim_off_restores_todays_command_and_env(self):
        self.assertIs(config.load()["worker_mcp_trim"], True)
        self.write(self.ccb / "config.json", {"worker_mcp_trim": False})
        cfg = config.load()
        on = self.argvs(self.meta(), dict(cfg, worker_mcp_trim=True))
        off = self.argvs(self.meta(), cfg)
        for a, b in zip(on, off):
            self.assertIsNone(self.servers(b))
            i = a.index("--strict-mcp-config")
            self.assertEqual(a[:i] + a[i + 3:], b)          # nothing else differs
        self.assertEqual(runner.mcp_env(self.meta(), cfg), {})

    def test_mcptrim_off_beacon_command_reads_config_itself(self):
        self.write(self.ccb / "config.json", {"worker_mcp_trim": False})
        self.assertNotIn("--strict-mcp-config", runner.beacon_command(self.meta()))


class Kinds(Base):
    def test_mcptrim_lab_worker_gets_labhand_and_beacon_only(self):
        for argv in self.argvs(self.meta(allow_labhand=True)):
            self.assertEqual(self.servers(argv), ["beacon", "labhand"])
            self.assertEqual(json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["labhand"], LAB)

    def test_mcptrim_lab_without_user_labhand_entry(self):
        self.write(self.home / ".claude.json", {"mcpServers": {"other": OTHER}})
        self.assertEqual(self.servers(self.argvs(self.meta(allow_labhand=True))[1]), ["beacon"])

    def test_mcptrim_lab_honours_claude_config_dir(self):
        cdir = Path(self.tmp.name) / "cdir"
        cdir.mkdir()
        self.write(cdir / ".claude.json", {"mcpServers": {}})
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(cdir)}):
            self.assertEqual(self.servers(self.argvs(self.meta(allow_labhand=True))[1]), ["beacon"])

    def test_mcptrim_mast_keeps_mast_server_not_direct_labhand(self):
        self.project({"beacon": BEACON, "mast": MAST}, ["mast"])
        meta = self.meta(allow_labhand=True, mast={"policy": "/r/mast/policy.toml"})
        for argv in self.argvs(meta):
            self.assertEqual(self.servers(argv), ["beacon", "mast"])

    def test_mcptrim_mac_allow_mac_and_hold_are_not_strict(self):
        self.project({"beacon": BEACON, "labhand-mac": MACS}, ["labhand-mac"])
        for meta in (self.meta(allow_mac=True), self.meta(holds=["mac-desktop"])):
            for argv in self.argvs(meta):
                self.assertIsNone(self.servers(argv))     # the desktop plugin needs a non-strict session
            env = runner.mcp_env(meta, config.load())
            self.assertEqual(env, {"ENABLE_TOOL_SEARCH": "true", "ENABLE_CLAUDEAI_MCP_SERVERS": "false"})

    def test_mcptrim_mac_other_hold_is_trimmed(self):
        self.assertEqual(self.servers(self.argvs(self.meta(holds=["kali"]))[1]), ["beacon"])

    def test_mcptrim_chrome_keeps_flag_and_trim(self):
        for argv in self.argvs(self.meta(chrome=True)):
            self.assertIn("--chrome", argv)
            self.assertEqual(self.servers(argv), ["beacon"])

    def test_mcptrim_unchanged_tokaudit_worker(self):
        meta = self.meta(strict_mcp=True, max_turns=12)
        argv = runner.claude_command(meta, config.load(), "brief")
        self.assertEqual(argv.count("--strict-mcp-config"), 1)
        self.assertNotIn("--mcp-config", argv)
        self.assertEqual(runner.mcp_env(meta, config.load()), {})

    def test_mcptrim_unchanged_termhandoff(self):
        argv = termhandoff.argv("claude", "sid", "/tmp/h.md", "n")
        self.assertEqual(argv.count("--strict-mcp-config"), 1)
        self.assertNotIn("--mcp-config", argv)


class Defer(Base):
    def test_mcptrim_defer_tool_search_env_for_workers(self):
        cfg = config.load()
        for meta in (self.meta(), self.meta(allow_labhand=True), self.meta(allow_mac=True)):
            self.assertEqual(runner.mcp_env(meta, cfg).get("ENABLE_TOOL_SEARCH"), "true")

    def test_mcptrim_defer_env_reaches_the_child(self):
        seen = {}

        class P:
            pid = 999999

        def popen(cmd, **kw):
            seen.update(kw["env"])
            return P()

        job = mock.Mock()
        job.p.side_effect = lambda n: Path(self.tmp.name) / n
        with mock.patch.object(runner.subprocess, "Popen", popen), \
                mock.patch.object(runner.jobkill, "Watch") as w, \
                mock.patch.object(runner, "stop_requested", return_value=False):
            w.return_value.start.return_value = None
            runner.spawn_child(job, ["x"], self.tmp.name, None, {}, runner.mcp_env(self.meta(), config.load()))
        self.assertEqual(seen.get("ENABLE_TOOL_SEARCH"), "true")
        self.assertEqual(seen.get("ENABLE_CLAUDEAI_MCP_SERVERS"), "false")
        self.assertNotIn("ANTHROPIC_API_KEY", seen)

    def test_mcptrim_defer_run_paths_pass_mcp_env(self):
        src = Path(runner.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count('spawn_child(job, cmd, meta["cwd"], err, state, mcp_env(meta, cfg))'), 1)
        self.assertEqual(src.count('spawn_child(job, cmd, meta["cwd"], err, state, env)'), 1)   # watch_mcp's env


class BeaconSetup(Base):
    """G-9 T4-fix: the tree exactly as beacon's setup leaves it (`.claude/settings.local.json` allowing mcp__beacon,
    no enabledMcpjsonServers) keeps `beacon`; other project servers keep the enabling rule."""

    def test_mcptrim_beaconsetup_real_shape_keeps_beacon(self):
        for meta in (self.meta(), {"cwd": str(self.proj)}):      # a beacon run / only the tree (check.sh's meta)
            args = runner.mcp_args(meta, {})
            self.assertEqual(self.servers(args), ["beacon"])
            self.assertEqual(json.loads(args[args.index("--mcp-config") + 1])["mcpServers"]["beacon"], BEACON)

    def test_mcptrim_beaconsetup_beacon_run_without_allow_rule(self):
        self.write(self.proj / ".claude" / "settings.local.json", {})
        self.assertEqual(self.servers(runner.mcp_args(self.meta(), {})), ["beacon"])
        self.assertEqual(self.servers(runner.mcp_args({"cwd": str(self.proj)}, {})), [])   # no run, no setup sign

    def test_mcptrim_beaconsetup_others_keep_enabling_rule(self):
        self.project({"beacon": BEACON, "mast": MAST, "stray": OTHER}, ["mast"])
        for argv in self.argvs(self.meta()):
            self.assertEqual(self.servers(argv), ["beacon", "mast"])          # no user-scope `other`, no stray

    def test_mcptrim_beaconsetup_committed_allow_does_not_count(self):
        self.write(self.proj / ".claude" / "settings.local.json", {})
        self.write(self.proj / ".claude" / "settings.json", {"permissions": {"allow": ["mcp__beacon"]}})
        self.assertEqual(self.servers(runner.mcp_args({"cwd": str(self.proj)}, {})), [])


class BeaconGuard(Base):
    """G-9 T4-fix: the watch command never starts strict unless its MCP config holds `beacon`."""

    def untrimmed(self, meta):
        self.write(self.ccb / "config.json", {"worker_mcp_trim": False})
        try:
            return runner.beacon_command(meta, "APPENDED", config.load())
        finally:
            os.unlink(self.ccb / "config.json")

    def test_mcptrim_beaconguard_watch_without_beacon_falls_back(self):
        self.project({"mast": MAST}, ["mast"])               # a tree whose project servers lack beacon
        meta, cfg = self.meta(), config.load()
        watch = runner.beacon_command(meta, "APPENDED", cfg)
        self.assertNotIn("--strict-mcp-config", watch)
        self.assertEqual(watch, self.untrimmed(meta))          # today's pre-T4 argv
        args, env, note = runner.watch_mcp(meta, cfg)
        self.assertEqual((args, env), ([], {}))
        self.assertIn("beacon", note)
        self.assertEqual(self.servers(runner.claude_command(meta, cfg, "b")), ["mast"])   # single job: trimmed

    def test_mcptrim_beaconguard_disabled_or_missing_file(self):
        self.write(self.proj / ".claude" / "settings.json", {"disabledMcpjsonServers": ["beacon"]})
        self.assertNotIn("--strict-mcp-config", runner.beacon_command(self.meta(), None, config.load()))
        os.unlink(self.proj / ".claude" / "settings.json")
        os.unlink(self.proj / ".mcp.json")
        self.assertNotIn("--strict-mcp-config", runner.beacon_command(self.meta(), None, config.load()))

    def test_mcptrim_beaconguard_beacon_present_stays_trimmed(self):
        args, env, note = runner.watch_mcp(self.meta(), config.load())
        self.assertEqual(self.servers(args), ["beacon"])
        self.assertEqual(env.get("ENABLE_TOOL_SEARCH"), "true")
        self.assertIsNone(note)

    def run_beacon(self):
        """run_beacon up to its child: -> ({cmd, env} given to spawn_child, runner.log's lines)."""
        seen, jd = {}, Path(self.tmp.name) / "job"
        jd.mkdir()
        job = mock.Mock()
        job.p.side_effect = lambda n: jd / n

        def spawn(job, cmd, cwd, err, state, env=None):
            seen.update(cmd=cmd, env=env)
            raise RuntimeError("stop here")

        with mock.patch.object(runner, "spawn_child", spawn), \
                mock.patch.object(runner.jobtokens, "session_names", return_value=[]):
            with self.assertRaises(RuntimeError):
                runner.run_beacon(job, self.meta(), config.load(), {})
        log = jd / "runner.log"
        return seen, (log.read_text(encoding="utf-8").splitlines() if log.exists() else [])

    def test_mcptrim_beaconguard_run_beacon_logs_one_line(self):
        self.project({"mast": MAST}, ["mast"])
        seen, lines = self.run_beacon()
        self.assertNotIn("--strict-mcp-config", seen["cmd"])
        self.assertEqual(seen["env"], {})
        self.assertEqual(len(lines), 1)
        self.assertIn("lacks beacon", lines[0])

    def test_mcptrim_beaconguard_run_beacon_trimmed_logs_nothing(self):
        seen, lines = self.run_beacon()
        self.assertEqual(self.servers(seen["cmd"]), ["beacon"])
        self.assertEqual(seen["env"].get("ENABLE_TOOL_SEARCH"), "true")
        self.assertEqual(lines, [])


if __name__ == "__main__":
    unittest.main()
