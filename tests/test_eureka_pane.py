# -*- coding: utf-8 -*-
"""The Eureka pane (docs/design/EUREKA.md "Pane plan"): pane 7, kind / role eureka, the launch argv
(`eureka_launch.command`), `POST /api/term/eureka` on a real board server on a thread (cookie / token / Origin / Host
refusals, idempotent open, close forgets), `pane_post` refusing pane 7, the CLI's one-shot login (revoked on every
path, never evicting a browser login), `reap` after IDLE_CLOSE with a given clock, `termrepos.register` / `in_use`.
Temp home; the PTY host runs a fake claude (a script that records its argv and then runs /bin/cat), never `claude`."""
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ports import closed_port
from term_helpers import ROOT, PATH, ServerBase, TermBase, key_of, wait_until

from ccbridge import (config, eureka_launch, eureka_pane, proctree, rulepack, termauth, termctx, termlaunch,
                      termrepos, termsess, webterm)


def _cookie_ok(header, port):
    """A login cookie in `header` is live on `port` (`termauth.session`)."""
    return termauth.session(header, port) is not None


REAL_PANE_COMMAND = termsess.pane_command          # the real launcher (termlaunch), captured before any patch
FAKE = """#!%s
import json, os, sys
out = os.environ["FAKE_ARGV_OUT"]
with open(out + "-tmp.%%d" %% os.getpid(), "w") as f:      # written aside, then renamed: a reader never sees it half
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, f)
os.replace(out + "-tmp.%%d" %% os.getpid(), out + ".%%d" %% os.getpid())
os.execv("/bin/cat", ["/bin/cat"])
""" % sys.executable


def write_fake(tmp):
    p = Path(tmp) / "fake-claude"
    p.write_text(FAKE)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


def req_doc(rid, repo, state, updated):
    return {"id": rid, "key": rid.lower(), "kind": "experiment", "repo": str(repo), "question": "q", "decision": "d",
            "state": state, "created": updated, "updated": updated, "history": []}


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


class FakeMixin:
    def fake_setup(self):
        self.fake = write_fake(self.tmp)
        self.argv_out = self.tmp / "argv"
        p = mock.patch.dict(os.environ, {"CCBRIDGE_CLAUDE": str(self.fake), "FAKE_ARGV_OUT": str(self.argv_out),
                                         "CLAUDE_CONFIG_DIR": str(self.tmp / "claude-config"),
                                         "ANTHROPIC_API_KEY": "sk-test-not-real", "BEACON_RUN": "/x/run",
                                         "CCBRIDGE_KILL_TAG": "job-x"})
        p.start()
        self.addCleanup(p.stop)

    def write_req(self, rid, repo, state, updated):
        d = self.home / "eureka" / "reqs" / rid
        d.mkdir(parents=True, exist_ok=True)
        (d / "req.json").write_text(json.dumps(req_doc(rid, repo, state, updated)))

    def recorded(self):
        files = wait_until(lambda: sorted(self.tmp.glob("argv.*")))
        return [json.loads(f.read_text()) for f in files]


# ---------------------------------------------------------------------------------------------- launch
class Launch(FakeMixin, TermBase):
    def setUp(self):
        super().setUp()
        self.fake_setup()

    def test_pane_constants(self):
        self.assertEqual(termsess.EUREKA_PANE, 7)
        self.assertEqual(list(termsess.PANES), list(range(8)))
        self.assertEqual(list(termlaunch.PANES), list(termsess.PANES))
        self.assertEqual(list(termrepos.PANES), list(termsess.PANES))
        self.assertEqual(termsess.kind(7), "eureka")
        self.assertEqual([termsess.kind(n) for n in range(7)], ["shell"] + ["claude"] * 6)

    def test_command_argv(self):
        cfg = config.load()
        a = eureka_launch.command(str(self.repo), cfg)
        b = eureka_launch.command(str(self.repo), cfg)
        self.assertEqual(a[0], str(self.fake))
        self.assertEqual(a[1:3], ["--permission-mode", "auto"])
        for flag in ("--settings", "--append-system-prompt", "--session-id"):
            self.assertEqual(a.count(flag), 1, flag)
        for flag in ("--plugin-dir", "--resume", "--chrome", "--model", "--effort", "-p", "--bare"):
            self.assertNotIn(flag, a)
        sid_a, sid_b = a[a.index("--session-id") + 1], b[b.index("--session-id") + 1]
        self.assertNotEqual(sid_a, sid_b)                       # a fresh conversation every open
        self.assertRegex(sid_a, r"^[0-9a-f-]{36}$")
        self.assertEqual(a.index("--session-id") + 2, len(a) - 1)   # the initial prompt: the last, positional
        self.assertTrue(a[-1].startswith("You are the Eureka orchestrator for repo ("))
        self.assertIn(f"ccbridge req list --repo {self.repo} --open", a[-1])
        self.assertIn("`ccbridge watch --once` in the background", a[-1])
        self.assertFalse(a[-1].startswith("-"))

    def test_settings_deny_and_allow(self):
        a = eureka_launch.command(str(self.repo), config.load())
        s = json.loads(a[a.index("--settings") + 1])["permissions"]
        home = os.path.realpath(self.home)
        self.assertIn(f"Edit(/{home}/scratch/eureka/**)", s["allow"])
        self.assertIn(f"Edit(/{home}/eureka/**)", s["deny"])
        self.assertIn(f"Edit(/{home}/term/**)", s["deny"])
        self.assertFalse(any("/eureka/**" in r and "scratch" not in r for r in s["allow"]))
        self.assertTrue((self.home / "scratch" / "eureka" / "repo").is_dir())

    def test_prompt_pack_and_fallback(self):
        src = self.tmp / "rules" / "src"
        with mock.patch.object(termlaunch, "RULES_DIR", src.parent), mock.patch.object(rulepack, "REQUIRED", {}):
            a = eureka_launch.command(str(self.repo), config.load())
            sp = a[a.index("--append-system-prompt") + 1]
            self.assertIn("built-in fallback", sp)                 # no source: the fallback, and said so
            self.assertIn(str(src), sp)
            self.assertIn("built-in fallback rules: tell Ve", a[-1])
            src.mkdir(parents=True)
            (src / "80-eureka.md").write_text("## loop\nnodes: eureka\nstep: always\nThe REQ loop from the source.\n")
            a = eureka_launch.command(str(self.repo), config.load())
            sp = a[a.index("--append-system-prompt") + 1]
            self.assertTrue(sp.startswith("The REQ loop from the source."))
            self.assertNotIn("fallback", sp)
            self.assertNotIn("fallback", a[-1])
            self.assertIn(str(eureka_launch.notes_path("repo")), sp)
            self.assertIn(termlaunch.board_link(config.load(), "repo"), sp)

    def test_pane_env_no_secret_key_or_marker(self):
        cmd = REAL_PANE_COMMAND(str(self.repo), 7, fresh=True)
        env = cmd["env"]
        self.assertEqual(env[termlaunch.PANE_VAR], "repo:eureka")
        for k in ("ANTHROPIC_API_KEY", "BEACON_RUN", "CCBRIDGE_KILL_TAG", termlaunch.TOKEN_VAR):
            self.assertNotIn(k, env)
        secret = termauth.ensure_secret()
        self.assertNotIn(secret, json.dumps(cmd))
        self.assertEqual(cmd["cwd"], str(self.repo))
        with self.assertRaises(ValueError):
            termlaunch.pane_command(str(self.repo), 7, model="opus")
        with self.assertRaises(ValueError):
            termlaunch.pane_command(str(self.repo), 8)

    def test_start_pane7_writes_role_and_started(self):
        key = key_of(self.repo)
        self.assertEqual(termsess.start(key, str(self.repo), 7, fresh=True), "running")
        d = termsess.pane_path(key, 7)
        self.assertFalse((d / "spec.json").exists())              # the host unlinks it once read (env on disk)
        role = json.loads((d / "role.json").read_text())
        self.assertEqual(role, {"role": "eureka", "repo": os.path.realpath(self.repo)})
        self.assertEqual(stat.S_IMODE(os.stat(d / "role.json").st_mode), 0o600)
        self.assertTrue((d / "started.json").exists())
        self.assertIn(7, termsess.listed(key))
        e = termctx.pane_entry(key, str(self.repo), 7)
        self.assertEqual((e["kind"], e["role"], e["state"]), ("eureka", "eureka", "running"))
        self.assertNotIn("model", e)                              # no prefs
        self.assertIn("context_tokens", e)
        termsess.start(key, str(self.repo), 1)
        self.assertFalse((termsess.pane_path(key, 1) / "role.json").exists())
        with self.assertRaises(ValueError):
            termsess.set_prefs(key, 7, model="opus")

    def test_eureka_role_record_whole_life(self):
        """C1: role.json {"role": "eureka", "repo": real} exists while pane 7 runs, survives a stop (still listed),
        is rewritten by a restart, and is gone once the pane is closed (forgotten)."""
        key = key_of(self.repo)
        d = termsess.pane_path(key, 7)
        want = {"role": "eureka", "repo": os.path.realpath(self.repo)}
        self.assertEqual(termsess.start(key, str(self.repo), 7, fresh=True), "running")
        self.assertTrue(termsess.host_alive(termsess.read_state(d), d))
        self.assertFalse((d / "spec.json").exists())
        self.assertEqual(json.loads((d / "role.json").read_text()), want)
        termsess.stop(key, 7)
        self.assertIn(7, termsess.listed(key))
        self.assertEqual(json.loads((d / "role.json").read_text()), want)   # the pane still exists: its role too
        self.assertEqual(termsess.start(key, str(self.repo), 7), "running")
        self.assertEqual(json.loads((d / "role.json").read_text()), want)
        self.assertEqual(termsess.forget(key, 7), "forgotten")
        self.assertFalse((d / "role.json").exists())
        self.assertFalse(d.exists())
        self.assertNotIn(7, termsess.listed(key))


# ---------------------------------------------------------------------------------------------- endpoint
class Endpoint(FakeMixin, ServerBase):
    CMD = staticmethod(REAL_PANE_COMMAND)                         # the real launcher: fake claude in the PTY

    def setUp(self):
        super().setUp()
        (self.home / "graph-server.pid").write_text(f"{os.getpid()}\n")       # the board runs in this process
        self.fake_setup()

    def eureka(self, op="open", **headers):
        return self.post("/api/term/eureka", {"repo": self.key, "op": op}, **headers)

    def test_eureka_role_record_open_idempotent_one_host_then_close_forgets(self):
        self.assertEqual(self.eureka(), (200, {"pane": 7, "state": "running"}))
        d = termsess.pane_path(self.key, 7)
        host = termsess.read_state(d)["host_pid"]
        self.assertEqual(self.eureka(), (200, {"pane": 7, "state": "already running"}))
        self.assertEqual(termsess.read_state(d)["host_pid"], host)
        rec = self.recorded()
        self.assertEqual(len(rec), 1)                             # one host, one claude
        argv = rec[0]["argv"]
        self.assertEqual(argv[:2], ["--permission-mode", "auto"])
        self.assertTrue(argv[-1].startswith("You are the Eureka orchestrator"))
        self.assertNotIn("ANTHROPIC_API_KEY", rec[0]["env"])
        self.assertEqual(rec[0]["env"]["CCBRIDGE_TERM_PANE"], "repo:eureka")
        st, h, b = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertTrue(any({"pane": 7, "kind": "eureka", "role": "eureka"}.items() <= p.items()
                            for p in json.loads(b)["panes"]), b)
        self.assertEqual(json.loads((d / "role.json").read_text())["role"], "eureka")   # eureka_role_record
        self.assertEqual(self.eureka("close"), (200, {"pane": 7, "state": "forgotten"}))
        self.assertFalse((d / "role.json").exists())
        self.assertFalse(d.exists())
        self.assertNotIn(7, termsess.listed(self.key))

    def test_refusals(self):
        body = {"repo": self.key, "op": "open"}
        st, _, _ = self.req("/api/term/eureka", "POST", headers={"X-CCB-Token": self.token, "Origin": self.origin},
                            body=body)
        self.assertEqual(st, 401)                                 # no cookie
        self.assertEqual(self.eureka(**{"X-CCB-Token": "0" * 64})[0], 403)            # wrong token
        st, _, _ = self.req("/api/term/eureka", "POST", headers={"Origin": self.origin, "Cookie": self.cookie},
                            body=body)
        self.assertEqual(st, 403)                                 # no token
        self.assertEqual(self.eureka(Origin="http://evil.example")[0], 403)           # foreign Origin
        self.assertEqual(self.eureka(Origin=f"http://127.0.0.1:{self.port + 1}")[0], 403)
        self.assertEqual(self.eureka(**{"Sec-Fetch-Site": "cross-site"})[0], 403)
        for host in ("evil.example", f"rebind.example:{self.port}"):                  # foreign Host
            st, _, _ = self.req("/api/term/eureka", "POST", host=host, headers=self.auth(), body=body)
            self.assertEqual(st, 403, host)
        self.assertEqual(self.post("/api/term/eureka", {"repo": self.key, "op": "start"})[0], 400)
        self.assertEqual(self.post("/api/term/eureka", {"repo": "nope", "op": "open"})[0], 404)
        self.assertEqual(self.req("/api/term/eureka", headers=self.auth())[0], 405)
        self.assertFalse(termsess.pane_path(self.key, 7).exists())  # nothing was started by any of them
        self.assertEqual(self.recorded() if list(self.tmp.glob("argv.*")) else [], [])

    def test_pane_post_refuses_pane7(self):
        self.assertEqual(self.eureka()[0], 200)
        for path, extra in (("start", {}), ("stop", {}), ("close", {}), ("prefs", {"model": "opus", "effort": None})):
            st, doc = self.post(f"/api/term/{path}", dict({"repo": self.key, "pane": 7}, **extra))
            self.assertEqual(st, 403, path)
            self.assertIn("opened and closed by ccbridge", doc["error"])
        self.assertEqual(termsess.status(self.key, 7)["state"], "running")
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 8})[0], 400)

    def test_websocket_attaches_to_pane7(self):
        self.assertEqual(self.eureka()[0], 200)
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane=7")
        self.assertEqual(ws.status, 101)
        ws.close_sock()

    def test_websocket_attaches_to_an_owner_eureka_and_the_tab_lists_it_running(self):
        """G-13 Eureka tab: a running `e:<owner>` Eureka attaches like pane 7 and is a "running" row of
        /api/term/eurekas; once closed (forgotten) the WebSocket refuses it."""
        self.gate()
        self.assertEqual(self.owner_post("open", "app:bob")[0], 200)
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane=e:app:bob")
        self.assertEqual(ws.status, 101)
        ws.close_sock()
        st, _, b = self.req(f"/api/term/eurekas?repo={self.key}", headers=self.auth())
        self.assertEqual([(r["pid"], r["state"]) for r in json.loads(b)["eurekas"]], [("e:app:bob", "running")], b)
        self.assertEqual(self.owner_post("close", "app:bob")[0], 200)
        ws = self.ws(f"/api/term/ws?repo={self.key}&pane=e:app:bob")
        self.assertEqual(ws.status, 400)
        ws.close_sock()

    # ------------------------------------------------------------------ the page's Restart
    def role_of(self, pid):
        """`eureka_role.caller_role()` as a process `pid` of this machine would get it (real hosts, a real `ps`)."""
        from ccbridge import eureka_role, orch_base
        with mock.patch.object(orch_base.os, "getpid", lambda: pid):
            return eureka_role.caller_role()

    def test_eureka_restart_new_host_alone_has_the_role(self):
        from ccbridge import orch_base
        self.assertEqual(self.eureka(), (200, {"pane": 7, "state": "running"}))
        d = termsess.pane_path(self.key, 7)
        self.recorded()
        old, real = termsess.read_state(d), os.path.realpath(self.repo)
        self.assertEqual(self.role_of(old["child_pid"]), ("eureka", real))
        self.assertEqual(self.eureka("restart"), (200, {"pane": 7, "state": "running"}))
        new = termsess.read_state(d)
        self.assertNotEqual(new["host_pid"], old["host_pid"])
        self.assertFalse(termsess.host_alive(old, d))
        self.assertEqual(list(orch_base._known_pane_hosts()), [new["host_pid"]])      # one host, the new one
        self.assertEqual(self.role_of(new["child_pid"]), ("eureka", real))
        for pid in (old["child_pid"], old["host_pid"], os.getpid()):
            self.assertEqual(self.role_of(pid), ("factory", None))
        self.assertEqual(json.loads((d / "role.json").read_text()), {"role": "eureka", "repo": real})
        rec = wait_until(lambda: [json.loads(f.read_text()) for f in sorted(self.tmp.glob("argv.*"), key=lambda p: p.stat().st_mtime)][1:])
        self.assertIn("--append-system-prompt", rec[0]["argv"])
        self.assertNotIn("ANTHROPIC_API_KEY", rec[0]["env"])
        self.assertEqual(termsess.listed(self.key), [1, 7])
        self.assertEqual(termctx.pane_entry(self.key, str(self.repo), 7)["rules"]["last"]["reason"], "restarted from the page")

    def test_eureka_restart_resumes_the_stored_conversation(self):
        seen = []

        def command(repo, pane, *, fresh=False, restart=None, **kw):
            seen.append((pane, fresh, restart))
            return {"argv": ["/bin/cat"], "cwd": str(self.repo), "env": {}}
        self.assertEqual(self.eureka()[0], 200)
        with mock.patch.object(termsess, "pane_command", command):
            self.assertEqual(self.eureka("restart")[0], 200)
        self.assertEqual([s[:2] + (s[2]["mode"],) for s in seen], [(7, False, "resume")])
        self.assertIn("ccbridge tick --wait 0", seen[0][2]["message"])          # its watch ended with the old host

    # ------------------------------------------------------------------ G-13: an owner's Eureka `e:<owner>`
    def owner_post(self, op, owner, **extra):
        return self.post("/api/term/eureka", dict({"repo": self.key, "op": op, "owner": owner}, **extra))

    def sessions(self):
        return json.loads((termsess.term_dir() / "sessions.json").read_text())

    def gate(self, ready=True):
        """The wave-2 role gate's flag (`eureka_ids.gate_ready`): owners' Eurekas start only once it is set."""
        from ccbridge import eureka_role
        p = mock.patch.object(eureka_role, "KNOWS_OWNERS", ready, create=True)
        p.start()
        self.addCleanup(p.stop)

    def test_eureka_owner_refused_until_role_gate_knows_owners(self):
        """Until eureka_role knows `e:` dirs, an owner's Eureka neither opens nor restarts (409, no dir: a process in
        it would count as Factory); the shared pane 7 opens and an owner pane still closes. G-13 W2-T4 set the flag
        (`eureka_role.KNOWS_OWNERS = True`), so the refusal is checked with it patched off."""
        self.gate(False)
        self.assertEqual(self.owner_post("open", "app:bob")[0], 409)
        self.assertEqual(self.owner_post("restart", "app:bob")[0], 409)
        self.assertFalse(termsess.pane_path(self.key, "e:app:bob").exists())
        self.assertEqual(self.owner_post("open", None), (200, {"pane": 7, "state": "running"}))
        self.gate()
        self.assertEqual(self.owner_post("open", "app:bob")[0], 200)
        self.gate(False)
        self.assertEqual(self.owner_post("close", "app:bob"), (200, {"pane": "e:app:bob", "state": "forgotten"}))
        self.assertEqual(self.eureka("close"), (200, {"pane": 7, "state": "forgotten"}))

    def test_eureka_owner_open_restart_close_own_dir_role_session_notes(self):
        """An owner's Eureka opens / restarts / closes through /api/term/eureka in its own dir (role.json owner), with
        its own conversation and notes file, while the shared pane 7 runs on untouched."""
        self.gate()
        real, pid = os.path.realpath(self.repo), "e:app:bob"
        self.assertEqual(self.eureka(), (200, {"pane": 7, "state": "running"}))
        d7 = termsess.pane_path(self.key, 7)
        host7 = termsess.read_state(d7)["host_pid"]
        self.recorded()
        self.assertEqual(self.owner_post("open", "app:bob"), (200, {"pane": pid, "state": "running"}))
        self.assertEqual(self.owner_post("open", "app:bob"), (200, {"pane": pid, "state": "already running"}))
        d = termsess.pane_path(self.key, pid)
        self.assertNotEqual(d, d7)
        self.assertEqual(json.loads((d / "role.json").read_text()), {"role": "eureka", "repo": real, "owner": "app:bob"})
        self.assertEqual(json.loads((d7 / "role.json").read_text()), {"role": "eureka", "repo": real})   # unchanged
        self.assertEqual(json.loads((d / "started.json").read_text())["pane"], pid)
        rec = wait_until(lambda: [r for r in self.recorded() if r["env"]["CCBRIDGE_TERM_PANE"] != "repo:eureka"])
        argv, env = rec[0]["argv"], rec[0]["env"]
        self.assertEqual(env["CCBRIDGE_TERM_PANE"], "repo:eureka:app:bob")
        sid = self.sessions()[f"{real}#{pid}"]
        self.assertNotEqual(sid, self.sessions()[f"{real}#7"])          # its own conversation
        self.assertEqual(argv[argv.index("--session-id") + 1], sid)
        prompt = argv[argv.index("--append-system-prompt") + 1]
        notes = eureka_launch.notes_path("repo", "app:bob")
        self.assertEqual(notes, self.home / "scratch" / "eureka" / "repo" / (eureka_pane.eureka_ids.slug("app:bob") + ".md"))
        self.assertIn(str(notes), prompt)
        self.assertIn("owner `app:bob`", prompt)
        self.assertIn("--mine", argv[-1])
        self.assertEqual(sorted(map(str, eureka_pane.eureka_ids.live(self.key))), ["7", pid])
        self.assertTrue(eureka_pane.is_open(real, pid))
        # restart: same dir, same conversation id, a new host; pane 7 untouched
        old = termsess.read_state(d)
        self.assertEqual(self.owner_post("restart", "app:bob"), (200, {"pane": pid, "state": "running"}))
        new = termsess.read_state(d)
        self.assertNotEqual(new["host_pid"], old["host_pid"])
        self.assertEqual(self.sessions()[f"{real}#{pid}"], sid)
        self.assertEqual(json.loads((d / "role.json").read_text())["owner"], "app:bob")
        self.assertEqual(termsess.read_state(d7)["host_pid"], host7)
        # close: forgets only the owner's pane
        self.assertEqual(self.owner_post("close", "app:bob"), (200, {"pane": pid, "state": "forgotten"}))
        self.assertFalse(d.exists())
        self.assertFalse(eureka_pane.is_open(real, pid))
        self.assertEqual(termsess.status(self.key, 7)["state"], "running")
        self.assertEqual(termsess.read_state(d7)["host_pid"], host7)
        self.assertEqual(self.eureka("close"), (200, {"pane": 7, "state": "forgotten"}))

    def test_eureka_owner_field_validated_400_nothing_started(self):
        before = sorted(os.listdir(termsess.term_dir()))
        for bad in ("", "app:Bob", "../../x/p1", "repo/p7", "repo", 7, ["app:bob"], {"x": 1}, True, "app:bob\n"):
            st, doc = self.owner_post("open", bad)
            self.assertEqual(st, 400, repr(bad))
            self.assertIn("owner", doc["error"])
        self.assertEqual(sorted(os.listdir(termsess.term_dir())), before)
        self.assertEqual(self.owner_post("open", None), (200, {"pane": 7, "state": "running"}))   # null = shared
        self.assertEqual(self.owner_post("restart", "repo/p2")[0], 409)       # never opens a pane
        self.assertFalse(termsess.pane_path(self.key, "e:repo/p2").exists())

    def test_eureka_owner_reap_closes_by_owner_reqs(self):
        """reap: an owner's Eureka stays while its owner has an open REQ and closes once idle; the shared pane 7
        keeps counting every REQ of its repo (as before)."""
        self.gate()
        real, now = os.path.realpath(self.repo), time.time()
        self.assertEqual(self.owner_post("open", "app:bob")[0], 200)
        self.assertEqual(self.owner_post("open", "app:amy")[0], 200)
        d = self.home / "eureka" / "reqs" / "REQ-1"
        d.mkdir(parents=True)
        (d / "req.json").write_text(json.dumps(dict(req_doc("REQ-1", real, "working", iso(now - 7200)), owner="app:bob")))
        cfg = dict(config.load(), graph_port=self.port)
        with mock.patch("ccbridge.boardserver.ensure_server", lambda c: (self.port, "")):
            lines = eureka_pane.reap(cfg, now=now + 2 * eureka_pane.IDLE_CLOSE)
        self.assertTrue(any("e:app:amy" in x and "closed" in x for x in lines), lines)
        self.assertTrue((termsess.pane_path(self.key, "e:app:bob") / "state.json").exists())
        self.assertFalse(termsess.pane_path(self.key, "e:app:amy").exists())

    def test_eureka_restart_auth(self):
        self.assertEqual(self.eureka()[0], 200)
        d = termsess.pane_path(self.key, 7)
        host = termsess.read_state(d)["host_pid"]
        body = {"repo": self.key, "op": "restart"}
        full = {"X-CCB-Token": self.token, "Origin": self.origin, "Cookie": self.cookie}
        for drop, want in (("Cookie", 401), ("X-CCB-Token", 403)):
            st, _, _ = self.req("/api/term/eureka", "POST", headers={k: v for k, v in full.items() if k != drop}, body=body)
            self.assertEqual(st, want, drop)
        self.assertEqual(self.eureka("restart", **{"X-CCB-Token": "0" * 64})[0], 403)
        self.assertEqual(self.eureka("restart", Origin="http://evil.example")[0], 403)
        self.assertEqual(self.eureka("restart", Origin=f"http://127.0.0.1:{self.port + 1}")[0], 403)
        self.assertEqual(self.req("/api/term/eureka", "POST", host="evil.example", headers=full, body=body)[0], 403)
        self.assertEqual(self.post("/api/term/eureka", {"repo": "nope", "op": "restart"})[0], 404)
        self.assertEqual(termsess.read_state(d)["host_pid"], host)                    # untouched by all of them
        self.assertEqual(self.post("/api/term/start", {"repo": self.key, "pane": 7})[0], 403)

    def test_eureka_restart_refusals_change_nothing(self):
        st, doc = self.eureka("restart")
        self.assertEqual(st, 409)                                                     # never opens a pane
        self.assertIn("not open", doc["error"])
        self.assertFalse(termsess.pane_path(self.key, 7).exists())
        self.assertEqual(self.eureka()[0], 200)
        d = termsess.pane_path(self.key, 7)
        host = termsess.read_state(d)["host_pid"]
        with mock.patch.object(eureka_pane, "wait_reason", lambda real: "t-b"):       # a worker's wiring in the checkout
            st, doc = self.eureka("restart")
        self.assertEqual((st, "t-b" in doc["error"]), (409, True))
        with mock.patch.object(termrepos, "renaming", lambda p: True):
            self.assertEqual(self.eureka("restart")[0], 409)
        with mock.patch.object(eureka_pane, "_restarting", {self.key}):               # a second click, another tab
            st, doc = self.eureka("restart")
        self.assertEqual((st, "already" in doc["error"]), (409, True))
        self.assertEqual(termsess.read_state(d)["host_pid"], host)
        self.assertEqual(eureka_pane._restarting, set())

    def test_eureka_restart_holds_the_guard_round_and_pane_locks(self):
        """No task wires the checkout, no automatic restart and no close in between; a close that waited then wins."""
        import fcntl
        import threading
        from ccbridge import termrestart
        self.assertEqual(self.eureka()[0], 200)
        seen, real_start = [], termsess.start
        closed = []

        def start(*a, **kw):
            fd = os.open(str(config.home() / "eureka_guard.lock"), os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("free")
            except OSError:
                seen.append("held")
            finally:
                os.close(fd)
            seen.append(termrestart._round.locked())
            t = threading.Thread(target=lambda: closed.append(eureka_pane.server_close(self.key)))
            t.start()
            t.join(0.2)
            seen.append(t.is_alive())
            self.addCleanup(t.join)
            return real_start(*a, **kw)
        with mock.patch.object(termsess, "start", start):
            self.assertEqual(self.eureka("restart"), (200, {"pane": 7, "state": "running"}))
        self.assertEqual(seen, ["held", True, True])
        self.assertTrue(wait_until(lambda: closed == ["forgotten"]))
        self.assertFalse(termsess.pane_path(self.key, 7).exists())                    # one end state: closed, no host left

    def test_eureka_restart_marker_names_the_req_it_works_on(self):
        self.assertEqual(self.eureka()[0], 200)
        d = termsess.pane_path(self.key, 7)
        busy = lambda: termctx.pane_entry(self.key, str(self.repo), 7)["rules"]["busy"]   # noqa: E731
        self.assertIsNone(busy())                                                     # no hook record, no REQ
        self.write_req("REQ-1", self.repo, "completed", iso(time.time()))
        self.write_req("REQ-2", self.tmp / "elsewhere", "working", iso(time.time()))
        (d / "activity.json").write_text(json.dumps({"state": "idle"}))
        self.assertEqual(busy(), "")
        self.write_req("REQ-3", self.repo, "working", iso(time.time()))
        self.assertEqual(busy(), "working on REQ-3")
        (d / "activity.json").write_text(json.dumps({"state": "busy"}))
        self.assertEqual(busy(), "working on REQ-3; turn running")

    # ------------------------------------------------------------------ the CLI side through this server
    def cfg(self):
        return dict(config.load(), graph_port=self.port)

    def logins(self):
        try:
            return json.loads((self.home / "term" / "logins.json").read_text())
        except OSError:
            return {}

    def test_ensure_open_and_close_one_shot_login_revoked(self):
        before = self.logins()
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "already running")) as es:
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(self.repo)), "running")
            self.assertEqual(self.logins(), before)               # the one-shot login is gone again
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(self.repo)), "already running")
            self.assertEqual(eureka_pane.close(self.cfg(), str(self.repo)), "closed")
            self.assertEqual(eureka_pane.close(self.cfg(), str(self.repo)), "not open")
        self.assertEqual(es.call_count, 3)
        self.assertEqual(self.logins(), before)
        self.assertTrue(_cookie_ok(self.cookie, self.port))  # the browser's login still works
        self.assertFalse(termsess.pane_path(self.key, 7).exists())

    def test_one_shot_login_revoked_on_error(self):
        before = self.logins()
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")), \
                mock.patch.object(eureka_pane, "_key", lambda real: "nope"):
            with self.assertRaises(eureka_pane.PaneError) as cm:
                eureka_pane.ensure_open(self.cfg(), str(self.repo))
        self.assertIn("404", str(cm.exception))
        self.assertEqual(self.logins(), before)

    def test_one_shot_login_never_evicts_browser_logins(self):
        browsers = [termauth.new_login(self.port, self.secret) for _ in range(termauth.MAX_LOGINS - 1)]
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            eureka_pane.ensure_open(self.cfg(), str(self.repo))
        self.assertEqual(len(self.logins()), termauth.MAX_LOGINS)
        for v in browsers:
            self.assertTrue(termauth.still_valid(v, self.port))
        self.assertTrue(_cookie_ok(self.cookie, self.port))

    @unittest.skipUnless(proctree._linux(), "the socket is Linux only")
    def test_client_uses_the_socket_and_not_the_port(self):
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "already running")), \
                mock.patch.object(eureka_pane, "_by_port", side_effect=AssertionError("the port was asked")), \
                mock.patch("ccbridge.boardproof.host", side_effect=AssertionError("the port was asked")):
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(self.repo)), "running")
            self.assertEqual(eureka_pane.close(self.cfg(), str(self.repo)), "closed")

    @unittest.skipUnless(proctree._linux(), "the socket is Linux only")
    def test_client_falls_back_to_the_port_of_a_board_without_a_socket(self):
        self.local.shutdown()
        self.local.server_close()
        before, real = self.logins(), eureka_pane._by_port
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "already running")), \
                mock.patch.object(eureka_pane, "_by_port", side_effect=real) as port:
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(self.repo)), "running")
        self.assertEqual(port.call_count, 2)                      # the token, then the open
        self.assertEqual(self.logins(), before)

    def test_client_never_sends_twice(self):
        """Sent, and the answer never came: the board may have done it, so the port is not asked as well."""
        for lost in (ConnectionError("gone"), TimeoutError("nothing for 60 s")):
            with mock.patch("ccbridge.boardsock.request", side_effect=lost) as sent, \
                    mock.patch.object(eureka_pane, "_by_port") as port, self.assertRaises(eureka_pane.PaneError):
                eureka_pane._http(self.port, "POST", "/api/term/eureka", {}, {"op": "open"})
            port.assert_not_called()
            self.assertEqual(sent.call_args.kwargs["timeout"], eureka_pane.HTTP_TIMEOUT)

    def test_no_board_server_is_pane_error(self):
        dead = closed_port(self.addCleanup)
        before = self.logins()
        if self.local:                                 # nor on the socket
            self.local.shutdown()
            self.local.server_close()
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=("x", "not started")):
            with self.assertRaises(eureka_pane.PaneError) as cm:
                eureka_pane.ensure_open(dict(config.load(), graph_port=dead), str(self.repo))
        self.assertIn("No ccbridge board answers", str(cm.exception))
        self.assertIn("(not started)", str(cm.exception))
        self.assertEqual(self.logins(), before)
        with mock.patch("ccbridge.boardserver.ensure_server", side_effect=OSError("boom")):
            with self.assertRaises(eureka_pane.PaneError):
                eureka_pane.ensure_open(self.cfg(), str(self.repo))

    def test_ensure_open_registers_unknown_repo(self):
        other = self.tmp / "other"
        other.mkdir()
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(other)), "running")
        self.assertIn(os.path.realpath(other), [r["path"] for r in termrepos.extra_repos()])
        self.assertIn(7, termsess.listed(key_of(other)))

    # ------------------------------------------------------------------ reap
    def test_reap_after_idle_close(self):
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            eureka_pane.ensure_open(self.cfg(), str(self.repo))
            launched = os.stat(termsess.pane_path(self.key, 7) / "role.json").st_mtime
            t0 = launched + 100
            self.write_req("REQ-1", self.repo, "completed", iso(t0))
            self.write_req("REQ-2", self.tmp / "elsewhere", "working", iso(t0))   # another repo's open REQ
            self.assertEqual(eureka_pane.reap(self.cfg(), now=t0 + eureka_pane.IDLE_CLOSE - 5), [])
            self.assertIn(7, termsess.listed(self.key))
            self.write_req("REQ-3", self.repo, "input_required", iso(t0 - 5000))  # open: never closed
            self.assertEqual(eureka_pane.reap(self.cfg(), now=t0 + 100000), [])
            self.write_req("REQ-3", self.repo, "canceled", iso(t0 - 5000))
            before = self.logins()
            lines = eureka_pane.reap(self.cfg(), now=t0 + eureka_pane.IDLE_CLOSE + 5)
        self.assertEqual(len(lines), 1)
        self.assertIn("closed the idle Eureka pane of repo", lines[0])
        self.assertNotIn(7, termsess.listed(self.key))
        self.assertEqual(self.logins(), before)

    def test_reap_rechecks_reqs_before_close_f02(self):
        """F02: a REQ opened after reap's scan (it lands while the board is being ensured) keeps its pane."""
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            eureka_pane.ensure_open(self.cfg(), str(self.repo))
        launched = os.stat(termsess.pane_path(self.key, 7) / "role.json").st_mtime

        def req_new(cfg):
            self.write_req("REQ-9", self.repo, "submitted", iso(time.time()))
            return self.origin, ""
        posted = []
        real_http = eureka_pane._http

        def spy(port, method, path, headers, body=None):
            posted.append((path, body))
            return real_http(port, method, path, headers, body)
        before = self.logins()
        with mock.patch("ccbridge.boardserver.ensure_server", side_effect=req_new), \
                mock.patch.object(eureka_pane, "_http", spy):
            lines = eureka_pane.reap(self.cfg(), now=launched + 3 * eureka_pane.IDLE_CLOSE)
        self.assertEqual(len(lines), 1)
        self.assertIn("kept the Eureka pane of repo", lines[0])
        self.assertFalse([b for p, b in posted if p == "/api/term/eureka"])           # no close was sent
        self.assertIn(7, termsess.listed(self.key))
        self.assertEqual(self.logins(), before)

    def test_server_close_if_idle_rechecks_under_lock_f02(self):
        """F02, board side: close with if_idle (reap) answers "kept" while the repo has an open REQ; a plain close
        (`eureka close`) still forgets the pane."""
        self.assertEqual(self.eureka(), (200, {"pane": 7, "state": "running"}))
        self.write_req("REQ-8", self.repo, "working", iso(time.time()))
        st, doc = self.post("/api/term/eureka", {"repo": self.key, "op": "close", "if_idle": True})
        self.assertEqual((st, doc), (200, {"pane": 7, "state": "kept"}))
        self.assertIn(7, termsess.listed(self.key))
        self.assertEqual(termsess.status(self.key, 7)["state"], "running")
        self.write_req("REQ-8", self.repo, "completed", iso(time.time()))
        st, doc = self.post("/api/term/eureka", {"repo": self.key, "op": "close", "if_idle": True})
        self.assertEqual((st, doc), (200, {"pane": 7, "state": "forgotten"}))
        self.assertEqual(self.eureka(), (200, {"pane": 7, "state": "running"}))
        self.write_req("REQ-7", self.repo, "working", iso(time.time()))
        self.assertEqual(self.eureka("close"), (200, {"pane": 7, "state": "forgotten"}))

    def test_reap_counts_from_launch_without_reqs(self):
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            eureka_pane.ensure_open(self.cfg(), str(self.repo))
            launched = os.stat(termsess.pane_path(self.key, 7) / "role.json").st_mtime
            self.write_req("REQ-1", self.repo, "completed", iso(launched - 10000))     # older than the launch
            self.assertEqual(eureka_pane.reap(self.cfg(), now=launched + 60), [])
            self.assertEqual(len(eureka_pane.reap(self.cfg(), now=launched + eureka_pane.IDLE_CLOSE + 1)), 1)
        self.assertNotIn(7, termsess.listed(self.key))

    # ------------------------------------------------------------------ a checkout-mode task's wiring
    def checkout_task(self, tid, worktree=False, status="running"):
        self.task(tid, self.repo)
        p = self.home / "tasks" / tid / "task.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), worktree=worktree, status=status)))

    def test_eureka_pane_waits_for_wiring_then_opens_after_the_task_ends(self):
        from ccbridge import orch_reqtasks
        self.checkout_task("t-b")
        self.write_req("REQ-1", self.repo, "submitted", iso(time.time()))     # `req new`: the REQ the pane is for
        (self.repo / "CLAUDE.md").write_text("# repo\n<!-- beacon worker rules -->\n")   # the task's wiring
        before = {n: (self.repo / n).read_bytes() for n in os.listdir(self.repo) if (self.repo / n).is_file()}
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            state = eureka_pane.ensure_open(self.cfg(), str(self.repo))
            self.assertTrue(state.startswith("waiting: the checkout holds task t-b's wiring; the Eureka pane of repo "
                                             "starts after t-b ends or moves to a worktree"), state)
            self.assertNotIn(7, termsess.listed(self.key))                    # never started into the wiring
            items = [i for i in orch_reqtasks.eureka_items(self.cfg(), "factory") if "req:wiring" in i["signals"]]
            self.assertEqual(len(items), 1)
            self.assertIn("req_wiring: the checkout holds task t-b's wiring", items[0]["lines"]["req:wiring"])
            self.assertEqual(eureka_pane.reap(self.cfg()), [])                # still there: still waits
            self.assertNotIn(7, termsess.listed(self.key))
            self.checkout_task("t-b", status="done")
            lines = eureka_pane.reap(self.cfg())
        self.assertEqual(lines, ["Eureka pane of repo: running (task t-b ended or moved)"])
        self.assertIn(7, termsess.listed(self.key))
        self.assertEqual([i for i in orch_reqtasks.eureka_items(self.cfg(), "factory") if "req:wiring" in i["signals"]],
                         [])
        after = {n: (self.repo / n).read_bytes() for n in os.listdir(self.repo) if (self.repo / n).is_file()}
        self.assertEqual(after, before)                                       # the task's wiring untouched

    def test_eureka_pane_waits_for_wiring_not_for_worktree_or_finished_tasks(self):
        self.checkout_task("t-w", worktree=True)
        self.checkout_task("t-d", status="abandoned")
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(self.repo)), "running")

    def test_eureka_pane_waits_for_wiring_check_and_open_hold_the_guard_lock(self):
        """ensure_open's check and open run under `eureka_pane.guard_lock()`, the lock of create_task's decision."""
        import fcntl
        seen = []

        def post(cfg, real, op, keep=None):
            fd = os.open(str(config.home() / "eureka_guard.lock"), os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("free")
            except OSError:
                seen.append("held")
            finally:
                os.close(fd)
            return "running"
        with mock.patch.object(eureka_pane, "_post", post):
            self.assertEqual(eureka_pane.ensure_open(self.cfg(), str(self.repo)), "running")
        self.assertEqual(seen, ["held"])

    def test_eureka_pane_waits_for_wiring_close_drops_the_wait(self):
        self.checkout_task("t-b")
        with mock.patch("ccbridge.boardserver.ensure_server", return_value=(self.origin, "")):
            self.assertTrue(eureka_pane.ensure_open(self.cfg(), str(self.repo)).startswith("waiting: "))
            self.assertEqual(len(eureka_pane.waiting_panes()), 1)
            self.assertEqual(eureka_pane.close(self.cfg(), str(self.repo)), "not open")
            self.assertEqual(eureka_pane.waiting_panes(), [])
            self.checkout_task("t-b", status="done")
            self.assertEqual(eureka_pane.reap(self.cfg()), [])                # nothing opened after a close
        self.assertNotIn(7, termsess.listed(self.key))

# ---------------------------------------------------------------------------------------------- guard: identity
class PaneGuardRound2(TermBase):
    """Round 2 review: the pane and a task name one checkout with different strings (F01), leftover wiring with no
    task (F02), a waiting marker without an open REQ (F03)."""

    def setUp(self):
        super().setUp()
        import subprocess
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "a.txt").write_text("x\n")
        for a in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
            subprocess.run(["git", "-c", "user.name=S", "-c", "user.email=s@example.invalid", *a], cwd=str(self.repo),
                           check=True, capture_output=True)
        self.top = os.path.realpath(self.repo)
        self.sub = os.path.join(self.top, "sub")
        self.posts = []
        for p in (mock.patch.object(eureka_pane, "_post", lambda c, real, op, keep=None: self.posts.append(
                      (real, op)) or "running"),
                  mock.patch.object(termrepos, "register", lambda real: False)):
            p.start()
            self.addCleanup(p.stop)

    def listed_pane(self, path, role=True):
        """Pane 7 listed as `termsess.start` leaves it for `path` (state.json; role.json unless `role` is false)."""
        d = termsess.pane_path(key_of(path), 7)
        d.mkdir(parents=True)
        (d / "state.json").write_text("{}")
        if role:
            (d / "role.json").write_text(json.dumps({"role": "eureka", "repo": os.path.realpath(path)}))

    def checkout_task(self):
        from ccbridge import tasks
        return tasks.new_task("work", repo=self.top, mode="beacon", worktree=False)

    def open_req(self, repo, rid="REQ-1"):
        d = self.home / "eureka" / "reqs" / rid
        d.mkdir(parents=True, exist_ok=True)
        (d / "req.json").write_text(json.dumps(req_doc(rid, repo, "submitted", iso(time.time()))))

    def wire(self):
        p = os.path.join(self.top, "." + "mcp.json")           # what a checkout-mode job's setup leaves
        with open(p, "w") as f:
            f.write('{"mcpServers": {"beacon": {"command": "x"}}}')
        return p

    def assert_forced(self, why="Eureka pane of repo runs: worktree"):
        from ccbridge.orch_base import OrchestratorError
        self.assertEqual(eureka_pane.decide_worktree(self.top, "auto", True), (True, why))
        with self.assertRaisesRegex(OrchestratorError, "Eureka pane of repo runs in the checkout"):
            eureka_pane.decide_worktree(self.top, "no", True)

    def case_variant(self):
        v = os.path.join(os.path.dirname(self.top), os.path.basename(self.top).upper())
        if not os.path.isdir(v):
            self.skipTest("case-sensitive file system: no case variant of the checkout")
        return v

    def test_pane_task_path_identity_pane_opened_in_a_subdirectory_forces_worktree(self):
        self.listed_pane(self.sub)
        self.assert_forced()

    def test_pane_task_path_identity_pane_opened_by_a_case_variant_forces_worktree(self):
        self.listed_pane(self.case_variant())
        self.assert_forced()

    def test_pane_task_path_identity_legacy_pane_without_role_record(self):
        """A listed pane without role.json is found through the paths ensure_open was given (an open REQ's)."""
        self.listed_pane(self.sub, role=False)
        self.assertEqual(eureka_pane.decide_worktree(self.top, "auto", True), (False, ""))   # nothing names it
        self.open_req(self.sub)
        self.assert_forced()

    def test_pane_task_path_identity_task_first_pane_from_subdir_or_case_variant_waits(self):
        t = self.checkout_task()
        names = [self.sub] + ([self.case_variant()] if os.path.isdir(self.top.upper()) else [])
        for name in names:
            self.assertTrue(eureka_pane.ensure_open({}, name).startswith(f"waiting: the checkout holds task {t.id}'s"))
        self.assertEqual(self.posts, [])

    def test_pane_task_path_identity_other_checkout_not_counted(self):
        other = self.tmp / "other"
        other.mkdir()
        self.listed_pane(other)
        self.checkout_task()
        self.assertEqual(eureka_pane.ensure_open({}, str(other)), "running")
        self.assertFalse(eureka_pane.pane_listed(self.top))

    def test_pane_waits_for_leftover_wiring_then_opens_once_removed(self):
        self.open_req(self.sub)
        mcp = self.wire()                                       # no open task: a failed teardown, a bare job, ...
        state = eureka_pane.ensure_open({}, self.sub)
        self.assertTrue(state.startswith(f"waiting: the checkout {self.top} holds beacon wiring no open task "
                                         f"explains ({mcp})"), state)
        self.assertEqual(self.posts, [])
        items = eureka_pane.wiring_items()
        self.assertEqual([(i["signals"], i["from_task"]) for i in items], [(["req:wiring"], "")])
        self.assertIn("sub: req_wiring: the checkout", items[0]["lines"]["req:wiring"])
        self.assertEqual(eureka_pane.retry_waiting({}), [])     # still wired: still waits, wiring untouched
        self.assertTrue(os.path.exists(mcp))
        self.assertEqual(self.posts, [])
        os.unlink(mcp)                                          # the Factory cleaned it up
        self.assertEqual(eureka_pane.retry_waiting({}),
                         ["Eureka pane of sub: running (the leftover wiring is gone)"])
        self.assertEqual(self.posts, [(self.sub, "open")])
        self.assertEqual(eureka_pane.waiting_panes(), [])

    def test_pane_waits_for_leftover_wiring_claude_beacon_dir_and_after_task_ends(self):
        self.open_req(self.top)
        t = self.checkout_task()
        self.assertIn(t.id, eureka_pane.ensure_open({}, self.top))
        os.makedirs(os.path.join(self.top, ".claude", "beacon"))
        t.update(status="abandoned")                            # teardown failed: the wiring stays
        self.assertEqual(eureka_pane.retry_waiting({}), [])
        self.assertIn("holds beacon wiring no open task explains", eureka_pane.wiring_items()[0]["attention"])
        self.assertEqual(self.posts, [])

    def test_waiting_marker_dropped_without_req_in_retry_waiting(self):
        eureka_pane.mark_waiting(self.top, "t-gone")
        self.assertEqual(eureka_pane.retry_waiting({}), ["Eureka pane of repo: no longer waits (no open REQ)"])
        self.assertEqual((self.posts, eureka_pane.waiting_panes()), ([], []))

    def test_waiting_marker_dropped_without_req_in_wiring_items(self):
        self.checkout_task()
        eureka_pane.mark_waiting(self.top, "t-x")
        self.open_req(self.sub, rid="REQ-2")                    # an open REQ of the checkout (by identity): kept
        self.assertEqual(len(eureka_pane.wiring_items()), 1)
        (self.home / "eureka" / "reqs" / "REQ-2" / "req.json").write_text(
            json.dumps(req_doc("REQ-2", self.sub, "done", iso(time.time()))))
        self.assertEqual(eureka_pane.wiring_items(), [])
        self.assertEqual(eureka_pane.waiting_panes(), [])


# ---------------------------------------------------------------------------------------------- auth, repos
class Rename(FakeMixin, TermBase):
    def setUp(self):
        super().setUp()
        self.fake_setup()

    def test_rename_moves_eureka_role_record_f01(self):
        """F01: `repo rename` rewrites pane 7's role.json to the new path (open_panes / reap still see the pane)
        and moves the Eureka notes dir scratch/eureka/<old name>/ to the new name."""
        from ccbridge import termrename
        old = os.path.realpath(self.tmp / "repo-old")
        os.mkdir(old)
        termsess.start(key_of(old), old, 7, fresh=True)
        self.assertEqual([rp for rp, _ in eureka_pane.open_panes()], [old])
        notes = eureka_launch.notes_dir("repo-old")
        notes.mkdir(parents=True, exist_ok=True)
        (notes / "notes.md").write_text("n")
        termsess.stop(key_of(old), 7)
        launched = os.stat(termsess.pane_path(key_of(old), 7) / "role.json").st_mtime_ns
        new = os.path.join(os.path.dirname(old), "repo-new")
        os.rename(old, new)
        termrename._migrate_pane_dirs(old, new)
        termrename._per_name_files("repo-old", "repo-new", False)
        d = termsess.pane_path(key_of(new), 7)
        self.assertEqual(json.loads((d / "role.json").read_text()), {"role": "eureka", "repo": new})
        self.assertEqual(os.stat(d / "role.json").st_mtime_ns, launched)   # launch time (reap's idle clock) kept
        self.assertIn(7, termsess.listed(key_of(new)))
        self.assertEqual([rp for rp, _ in eureka_pane.open_panes()], [new])
        self.assertEqual((eureka_launch.notes_dir("repo-new") / "notes.md").read_text(), "n")
        self.assertFalse(notes.exists())

    def test_rename_undo_restores_eureka_role_record_f01(self):
        """A failed rename's undo puts pane 7's dir and role.json back under the old path."""
        from ccbridge import termrename
        old = os.path.realpath(self.tmp / "repo-old")
        os.mkdir(old)
        termsess.start(key_of(old), old, 7, fresh=True)
        termsess.stop(key_of(old), 7)
        new = os.path.join(os.path.dirname(old), "repo-new")
        undos = termrename._migrate_pane_dirs(old, new)
        self.assertEqual(termrename._undo_all(undos), [])
        d = termsess.pane_path(key_of(old), 7)
        self.assertEqual(json.loads((d / "role.json").read_text()), {"role": "eureka", "repo": old})
        self.assertEqual([rp for rp, _ in eureka_pane.open_panes()], [old])


    def test_rename_moves_owner_eureka_dir_owner_kept(self):
        """`repo rename` moves an owner's Eureka dir (stopped too) to the new key with its owner kept, its role.json
        repointed, its conversation re-keyed and its per-owner notes file moved with scratch/eureka/<name>/."""
        from ccbridge import eureka_ids, termrename
        old = os.path.realpath(self.tmp / "repo-old")
        os.mkdir(old)
        pid = "e:repo-old/p2"
        termsess.start(key_of(old), old, pid, fresh=True)
        termsess.start(key_of(old), old, 7, fresh=True)
        sid = termlaunch.session_for(old, pid)[0]                 # the launcher is a stand-in here (TermBase)
        notes = eureka_launch.notes_path("repo-old", "repo-old/p2")
        notes.parent.mkdir(parents=True)
        notes.write_text("n")
        self.assertEqual(eureka_ids.pids_of(key_of(old))[8:], [pid])
        new = os.path.join(os.path.dirname(old), "repo-new")
        self.assertEqual(sorted(map(str, termrename._stop_panes(old))), sorted(map(str, [(key_of(old), 7), (key_of(old), pid)])))
        os.rename(old, new)
        termrename._migrate_pane_dirs(old, new)
        termrename._set_sessions([old], new, [])
        termrename._per_name_files("repo-old", "repo-new", False)
        self.assertFalse(termsess.pane_path(key_of(old), pid).exists())
        d = termsess.pane_path(key_of(new), pid)
        self.assertEqual(json.loads((d / "role.json").read_text()), {"role": "eureka", "repo": new, "owner": "repo-old/p2"})
        self.assertEqual(json.loads((termsess.term_dir() / "sessions.json").read_text())[f"{new}#{pid}"], sid)
        self.assertEqual(sorted((rp, str(p)) for rp, p, _ in eureka_ids.open_pids()), [(new, "7"), (new, pid)])
        self.assertEqual((eureka_launch.notes_dir("repo-new") / notes.name).read_text(), "n")

    def test_rename_moves_owner_eureka_dir_without_role_json(self):
        """The pane deleted its own role.json: rename still stops and moves its dir (started.json / sessions.json
        name the pid, the dir name proves it)."""
        from ccbridge import eureka_ids, termrename
        old = os.path.realpath(self.tmp / "repo-old")
        os.mkdir(old)
        pid = "e:app:bob"
        termsess.start(key_of(old), old, pid, fresh=True)
        termsess.stop(key_of(old), pid)
        (termsess.pane_path(key_of(old), pid) / "role.json").unlink()
        self.assertEqual(eureka_ids.pids_of(key_of(old))[8:], [pid])
        new = os.path.join(os.path.dirname(old), "repo-new")
        os.rename(old, new)
        termrename._migrate_pane_dirs(old, new)
        self.assertFalse(termsess.pane_path(key_of(old), pid).exists())
        self.assertTrue(termsess.pane_path(key_of(new), pid).is_dir())

    def test_owner_eureka_rules_restart_round(self):
        """The automatic restart round handles an owner's Eureka: its session id reads back (termctx) and a stale
        rules fingerprint restarts it when idle, no ValueError (pid 7 the same)."""
        from ccbridge import termctx, termrestart
        repo = os.path.realpath(self.tmp / "repo-r")
        os.mkdir(repo)
        pid = "e:app:bob"
        sid = termlaunch.session_for(repo, pid)[0]
        self.assertEqual(termctx.session_id(repo, pid), sid)
        self.assertEqual(termctx.usage(repo, pid).get("context_tokens"), None)
        for p in (pid, 7):
            d = termsess.pane_dir(key_of(repo), p)
            (d / "started.json").write_text(json.dumps({"key": key_of(repo), "repo": repo, "pane": p,
                                                        "rules": "0" * 64}))
        with mock.patch.object(termrestart, "_blocked", lambda *a, **k: ""), \
                mock.patch.object(termrestart, "idle", lambda d, now=None: (True, "")), \
                mock.patch.object(termrestart, "restart", return_value="restarted") as rs:
            out = termrestart.check_all({"pane_auto_restart": True})
        self.assertEqual(out.get((key_of(repo), pid)), "restarted", out)
        self.assertEqual(out.get((key_of(repo), 7)), "restarted", out)


class AuthAndRepos(FakeMixin, TermBase):
    def setUp(self):
        super().setUp()
        self.fake_setup()

    def test_revoke_drops_only_that_login(self):
        s = termauth.ensure_secret()
        a, b = termauth.new_login(9, s), termauth.new_login(9, s, ttl=60)
        self.assertTrue(termauth.still_valid(b, 9))
        termauth.revoke(b)
        self.assertFalse(termauth.still_valid(b, 9))
        self.assertTrue(termauth.still_valid(a, 9))
        termauth.revoke("not-a-cookie")
        termauth.revoke(None)
        self.assertTrue(termauth.still_valid(a, 9))

    def test_ttl_login_expires(self):
        s = termauth.ensure_secret()
        v = termauth.new_login(9, s, ttl=60)
        rec = json.loads((self.home / "term" / "logins.json").read_text())
        self.assertLess(max(r["exp"] for r in rec.values()), time.time() + 61)
        self.assertTrue(termauth.still_valid(v, 9))

    def test_register(self):
        self.assertTrue(termrepos.register(str(self.repo)))
        self.assertFalse(termrepos.register(str(self.repo) + "/"))   # the same real path: no second row
        rows = [r for r in termrepos.extra_repos() if r["path"] == os.path.realpath(self.repo)]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "repo")
        self.assertTrue(termrepos.known(os.path.realpath(self.repo)))
        with self.assertRaises(ValueError):
            termrepos.register(str(self.tmp / "missing"))

    def test_in_use_names_open_reqs(self):
        real = os.path.realpath(self.repo)
        termrepos.register(real)
        self.assertIsNone(termrepos.in_use(real))
        self.write_req("REQ-4", real, "working", iso(time.time()))
        self.write_req("REQ-5", real, "completed", iso(time.time()))
        why = termrepos.in_use(real)
        self.assertIn("REQ-4", why)
        self.assertNotIn("REQ-5", why)
        (self.home / "eureka" / "reqs" / "REQ-6").mkdir()
        (self.home / "eureka" / "reqs" / "REQ-6" / "req.json").write_text("{broken")   # skipped, never raises
        self.write_req("REQ-4", real, "failed", iso(time.time()))
        self.assertIsNone(termrepos.in_use(real))

    def test_open_reqs_and_times(self):
        self.write_req("REQ-1", self.repo, "submitted", "2026-11-30T10:00:00+0100")
        self.write_req("REQ-2", self.repo, "rejected", "2026-11-30T11:00:00+01:00")
        self.assertEqual([r["id"] for r in eureka_pane.open_reqs(str(self.repo))], ["REQ-1"])
        self.assertEqual(eureka_pane.open_reqs(str(self.tmp)), [])
        self.assertEqual(eureka_pane.last_activity(str(self.repo)),
                         eureka_pane._ts("2026-11-30T10:00:00+0000"))
        self.assertIsNone(eureka_pane._ts("yesterday"))


class DeleteEurekaNotes(__import__("test_repo_delete").DeleteBase):
    def test_delete_eureka_notes_set_aside_and_restored(self):
        """`repo delete` sets the Eureka pane's notes dir scratch/eureka/<name>/ aside with the Claude panes' notes, so
        a later repo of the same name starts without them; an undone set-aside puts them back."""
        from ccbridge import termdelete
        notes = eureka_launch.notes_dir("new-repository")
        notes.mkdir(parents=True, exist_ok=True)
        (notes / "notes.md").write_text("old eureka notes")
        keep = termdelete._set_aside(self.path, "new-repository", set())
        self.assertFalse(notes.exists())
        termdelete._restore(keep)
        self.assertEqual((notes / "notes.md").read_text(), "old eureka notes")
        termdelete.delete(self.path, confirm_name="new-repository", mover=self.mover)
        self.assertFalse(notes.exists())
        termrepos.create(str(self.work))                          # a new repo of the same name
        self.assertFalse(eureka_launch.notes_dir("new-repository").exists())


    def test_delete_eureka_notes_case_collision_keeps_the_live_repos_files(self):
        """APFS ignores case: deleting repo `foo` while a known repo `Foo` lives must not set aside Foo's per-name files
        (scratch/eureka/Foo = scratch/eureka/foo); they are compared by identity, not by name string."""
        from ccbridge import termdelete, termlaunch
        root = Path(tempfile.mkdtemp(dir=self.work.parent))
        (root / "CaseProbe").touch()
        if not (root / "caseprobe").exists():
            self.skipTest("case-sensitive file system")
        other, gone = root / "y" / "Foo", root / "x" / "foo"
        other.mkdir(parents=True)
        gone.mkdir(parents=True)
        notes = eureka_launch.notes_dir("Foo")
        notes.mkdir(parents=True, exist_ok=True)
        (notes / "notes.md").write_text("Foo's live Eureka notes")
        claude = termlaunch.notes_path("Foo", termlaunch.CLAUDE_PANES[0])
        claude.parent.mkdir(parents=True, exist_ok=True)
        claude.write_text("Foo's pane notes")
        override = termlaunch.override_path("Foo")
        override.parent.mkdir(parents=True, exist_ok=True)
        override.write_text("Foo's override")
        keep = termdelete._set_aside(os.path.realpath(gone), "foo", {os.path.realpath(other)})
        self.assertTrue((notes / "notes.md").exists())
        self.assertTrue(claude.exists())
        self.assertTrue(override.exists())
        self.assertEqual(sorted(os.listdir(keep)), ["manifest.json"])
        termdelete._set_aside(os.path.realpath(gone), "foo", set())            # no live Foo: set aside as before
        self.assertFalse(notes.exists())
        self.assertFalse(claude.exists())


if __name__ == "__main__":
    unittest.main()
