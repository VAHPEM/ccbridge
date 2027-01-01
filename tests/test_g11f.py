# -*- coding: utf-8 -*-
"""G-11 F (REQ-22): the context-threshold pane restart behind config `pane_ctx_restart` (ctx_restart), its no-loop
mark (no_loop), and the pane attribution of every orchestrator decision (pane_attr). Panes: real PTY hosts running
`cat` on a temporary home (test_term_restart's RestartBase), never `claude`; the handoff fork is a shell script."""
import json
import os
from unittest import mock

from test_term_restart import RestartBase

from ccbridge import config, termctx, termctxrestart, termlaunch, termrestart, termsess

SID = "11111111-2222-3333-4444-555555555555"
GOOD = 'printf "<!-- ccbridge handoff %s -->\\nHANDOFF: goal X\\n" "$2" > "$1"'


class CtxBase(RestartBase):
    def setUp(self):
        super().setUp()
        self.name = termlaunch.repo_name(os.path.realpath(self.repo))
        self.cfg["pane_ctx_restart"] = {self.name: 100000}
        self.tokens = 120000

    def last(self):
        return termrestart.last_restart(os.path.realpath(self.repo), 1)

    def idle_pane(self):
        d = self.start(1)
        self.hook(d, "prompt")
        self.hook(d, "stop")
        return d


class TestCtxRestart(CtxBase):
    def test_g11f_ctx_restart_idle_fresh_pane_over_threshold_restarts_in_summary(self):
        d = self.idle_pane()
        self.fork(GOOD)
        pid = self.host()
        self.assertFalse(termrestart.stale(json.loads((d / "started.json").read_text()))[0], "rules are current")
        self.assertEqual(self.check(), "handoff being written")
        self.assertEqual(pid, self.host(), "the pane is not touched while its fork writes")
        with mock.patch.object(termrestart, "note_watch", lambda d, pane: True):     # its watch was armed
            self.round_until("restarted")
        spec = self.cmd.calls[-1]["restart"]
        self.assertIn("(its context reached its restart threshold)", spec["message"])
        self.assertEqual(spec["mode"], "summary")
        self.assertIn("HANDOFF: goal X", spec["handoff"])
        self.assertIn("its context grew too large", spec["handoff"])
        self.assertFalse((d / "input.json").exists(), "nothing typed into the pane")
        e = self.last()
        self.assertEqual((e["mode"], e["reason"], e["trigger"], e["session"], e["context_tokens"]),
                         ("summary", "context >= 100000", "context", SID, 120000))

    def test_g11f_ctx_restart_off_or_below_changes_nothing(self):
        self.idle_pane()
        self.fork(GOOD)
        pid = self.host()
        for table in ({}, {self.name: False}, {self.name: 100000, f"{self.name}:1": False}, {"other": 1000}):
            self.cfg["pane_ctx_restart"] = table
            self.assertEqual(self.check(), "fresh", table)
        self.cfg["pane_ctx_restart"] = {f"{self.name}:1": 130000}           # below the pane's own threshold
        self.assertEqual(self.check(), "fresh")
        self.assertEqual(pid, self.host())
        self.assertEqual(self.cmd.calls[1:], [])
        self.assertIsNone(self.last())
        self.assertEqual(config.DEFAULTS["pane_ctx_restart"], {}, "off by default")

    def test_g11f_ctx_restart_busy_pane_waits(self):
        d = self.start(1)
        self.fork(GOOD)
        pid = self.host()
        self.assertEqual(self.check(), "no hook signal yet")
        self.hook(d, "prompt")
        self.assertEqual(self.check(), "turn running")
        self.hook(d, "wait", {"notification_type": "permission_prompt"})
        self.assertEqual(self.check(), "waiting for Ve's answer")
        self.assertEqual(pid, self.host(), "a busy pane is never restarted")
        self.cfg["pane_auto_restart"] = False
        self.hook(d, "stop")
        self.assertEqual(self.check(), "auto restart off (pane_auto_restart)")
        self.assertEqual(pid, self.host())

    def test_g11f_ctx_restart_never_pane0_or_eureka(self):
        repo = os.path.realpath(self.repo)
        table = {"pane_ctx_restart": {self.name: 60000, **{f"{self.name}:{n}": 60000 for n in range(8)}}}
        self.assertEqual([termctxrestart.threshold(table, repo, n) for n in range(8)],
                         [None, 60000, 60000, 60000, 60000, 60000, 60000, None])
        self.start(0)
        self.assertEqual(self.check(0), "not a claude pane")

    def test_g11f_ctx_restart_config_validation(self):
        path = self.home / "config.json"
        path.write_text(json.dumps({"pane_ctx_restart": {"r": 150000, "r:2": False}}))
        self.assertEqual(config.load()["pane_ctx_restart"], {"r": 150000, "r:2": False})
        for bad in ([], {"r": True}, {"r": 0}, {"r": "150000"}, {"r": 1.5}, {"r": 49999}):
            path.write_text(json.dumps({"pane_ctx_restart": bad}))
            with self.assertRaises(SystemExit):
                config.load()
        path.unlink()


class TestNoLoop(CtxBase):
    def test_g11f_no_loop_fallback_marks_the_conversation(self):
        d = self.idle_pane()
        self.fork("exit 3")                                   # no valid handoff: --resume, same conversation
        self.assertEqual(self.check(), "handoff being written")
        self.round_until("restarted")
        self.assertEqual(self.cmd.calls[-1]["restart"], {"mode": "resume"})
        e = self.last()
        self.assertEqual((e["trigger"], e["session"]), ("context", SID))
        self.assertIn("context >= 100000; no handoff", e["reason"])
        self.assertTrue(termctxrestart.marked(self.key, 1, SID))
        self.hook(d, "prompt")
        self.hook(d, "stop")
        pid, n = self.host(), len(self.cmd.calls)
        for _ in range(3):
            self.assertEqual(self.check(), "fresh", "the same big conversation never fires again")
        self.assertEqual((pid, n), (self.host(), len(self.cmd.calls)))
        with mock.patch.object(termctx, "session_id", lambda repo, pane: "99999999-2222-3333-4444-555555555555"):
            self.assertEqual(self.check(), "handoff being written", "a new conversation is eligible again")

    def test_g11f_no_loop_rules_change_still_restarts_a_marked_pane(self):
        d = self.idle_pane()
        self.fork(GOOD)
        termctxrestart.mark(self.key, 1, SID)
        self.assertEqual(self.check(), "fresh")
        self.change_rules()
        self.assertEqual(self.check(), "restarted", "rules-change restart as today (below pane_resume_max_tokens)")
        self.assertEqual(self.cmd.calls[-1]["restart"]["mode"], "resume")
        e = self.last()
        self.assertEqual(e["trigger"], "rules")
        self.assertTrue(e["reason"].startswith("rules updated ("), e)
        self.assertNotIn("context >=", e["reason"])
        self.assertTrue(d.exists())

    def test_g11f_no_loop_low_threshold_or_fresh_handoff_conversation(self):
        new, other = "99999999-2222-3333-4444-555555555555", "88888888-2222-3333-4444-555555555555"
        path = self.home / "config.json"                       # floor: a threshold below CTX_MIN is refused
        for low in (20000, 1500, config.CTX_MIN - 1):
            path.write_text(json.dumps({"pane_ctx_restart": {self.name: low}}))
            with self.assertRaises(SystemExit):
                config.load()
            self.assertIsNone(termctxrestart.threshold({"pane_ctx_restart": {self.name: low}}, self.repo, 1))
        path.write_text(json.dumps({"pane_ctx_restart": {self.name: config.CTX_MIN}}))
        self.assertEqual(config.load()["pane_ctx_restart"], {self.name: config.CTX_MIN})
        path.unlink()
        d = self.idle_pane()                                    # guard: the handoff's own conversation starts big
        self.fork(GOOD)
        with mock.patch("ccbridge.termrestart.note_watch", lambda d, pane: True):
            self.round_until("restarted")
        self.assertEqual((self.last()["trigger"], self.cmd.calls[-1]["restart"]["mode"]), ("context", "summary"))
        with mock.patch.object(termctx, "session_id", lambda repo, pane: new):
            self.hook(d, "prompt")
            self.hook(d, "stop")
            for _ in range(3):
                self.assertEqual(self.check(), "fresh", "started at or above the limit: never fires")
        self.assertTrue(termctxrestart.marked(self.key, 1, new))
        with mock.patch.object(termctx, "session_id", lambda repo, pane: other):
            self.assertEqual(self.check(), "handoff being written", "a later conversation grew past it itself")

    def test_g11f_no_loop_handoff_conversation_below_limit_stays_eligible(self):
        new = "99999999-2222-3333-4444-555555555555"
        termctxrestart.started(self.key, 1, SID)
        self.tokens = 40000                                     # the new conversation starts small ...
        d = self.idle_pane()
        self.fork(GOOD)       # before the `with`: fork's own session_id patcher must not outlive (and restore) ours
        with mock.patch.object(termctx, "session_id", lambda repo, pane: new):
            self.assertEqual(self.check(), "fresh")
            self.assertFalse(termctxrestart.marked(self.key, 1, new))
            self.tokens = 120000                                # ... and grows past the threshold by itself
            self.hook(d, "prompt")
            self.hook(d, "stop")
            self.assertEqual(self.check(), "handoff being written")

    def test_g11f_no_loop_mark_keeps_the_last_ids(self):
        for i in range(termctxrestart.KEEP + 5):
            termctxrestart.mark("k", 1, f"s{i}")
        self.assertFalse(termctxrestart.marked("k", 1, "s0"))
        self.assertTrue(termctxrestart.marked("k", 1, f"s{termctxrestart.KEEP + 4}"))
        self.assertFalse(termctxrestart.marked("k", 2, f"s{termctxrestart.KEEP + 4}"))
        self.assertFalse(termctxrestart.marked("k", 1, None))


# --- pane attribution of every orchestrator decision ---------------------------------------------------------------
import contextlib  # noqa: E402
import re  # noqa: E402

from test_eureka_tasks import EurekaBase  # noqa: E402

from ccbridge import (eureka_store as store, orch_finish, orch_ident, orch_merge, orch_trigger, orchestrator, tasks,  # noqa: E402
                      termrepos)


def heads(t):
    """[(op target, first body line)] of the task's decisions.md."""
    return re.findall(r"(?m)^## \S+ · (.+?)\n(.*)$", tasks.resolve(t.id).read("decisions.md"))


class PaneAttrBase(EurekaBase):
    @contextlib.contextmanager
    def in_pane(self, n=3):
        """This process runs under pane `n`'s PTY host (ancestry patched as test_g11c does); the pane dir as the host
        writes it: state.json with the repo and no pane number."""
        real = os.path.realpath(self.repo)
        d = termsess.pane_path(termrepos.pane_keys(real)[0], n)
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps({"state": "running", "repo": real}))
        with mock.patch("ccbridge.orch_base.pane_host_ancestor", return_value="tagP"), \
                mock.patch("ccbridge.orch_base._known_pane_hosts", return_value={99: (d, "tagP", "x")}):
            orch_ident.forget()
            try:
                yield f"pane={termlaunch.repo_name(real)}:{n}; pane_id={d.name}"
            finally:            # who calls is kept per process: the next test's caller is not this pane
                orch_ident.forget()

    def task(self):
        before = {t.id for t in tasks.all_tasks()}
        self.ok("task", "new", "--repo", self.repo, "--spec", self.spec, "--checklist", self.ck, "--no-window")
        (t,) = [t for t in tasks.all_tasks() if t.id not in before]
        return t


class TestPaneAttr(PaneAttrBase):
    def test_g11f_pane_attr_task_ops_from_a_pane(self):
        with self.in_pane(3) as want:
            t = self.task()
            self.ok("task", "hold", t.id, "gpu", "--why", "needs it")
            self.ok("task", "abandon", t.id, "--why", "not needed any more")
            line = orch_trigger.Logger(tasks.resolve(t.id), False, None, (None, None)).line()
        got = dict(heads(t))
        self.assertEqual(got[f"task new {t.id}"], want)
        self.assertEqual(got[f"hold {t.id}"], want)
        self.assertEqual(got[f"task abandon {t.id}"], want)
        self.assertTrue(line.endswith("; " + want), line)        # a continue's line carries the same fields
        text = tasks.resolve(t.id).read("decisions.md")
        self.assertRegex(text, rf"task new {t.id}\n{re.escape(want)}\ntitle=\"[^\n]*\"; repo=repo; worktree=(yes|no); "
                               r"mode=\S+; model=opus; model_why=\"[^\n]+\"\n")
        self.assertIn("was=", text.split(f"task abandon {t.id}")[1])

    def test_g11f_pane_attr_outside_a_pane_is_dash(self):
        t = self.task()
        self.ok("task", "abandon", t.id, "--why", "not needed any more")
        got = heads(t)
        self.assertGreaterEqual(len(got), 2, got)
        self.assertEqual({line for _, line in got}, {"pane=-"}, got)
        self.assertEqual(orch_trigger.label(), "-")

    def test_g11f_pane_attr_finish_and_enqueue_are_decisions(self):
        t = self.task()
        self.ok("task", "abandon", t.id, "--why", "set up only")       # its job stopped; the decisions below are faked
        res = {"merged": False, "commit": None, "trailers": []}
        with self.in_pane(2) as want, \
                mock.patch.object(orch_finish, "finish_prepare", return_value=([], res)), \
                mock.patch.object(orch_finish, "finish_close", return_value=["closed"]):
            self.assertEqual(orch_finish.finish_task(tasks.resolve(t.id), config.load(), commit=False), ["closed"])
        t.update(worktree=True, base_branch="main", status="done")
        with self.in_pane(4) as want4, \
                mock.patch.object(orch_merge.mergeq, "queue_on", return_value=True), \
                mock.patch.object(orch_merge.mergeq, "suite_command", return_value="true"), \
                mock.patch.object(orch_merge, "merge_refusal", return_value=None), \
                mock.patch.object(orch_merge.mergeq, "update", return_value=1), \
                mock.patch.object(orch_merge.mergeq, "ensure_runner", return_value=[]):
            orchestrator.merge_enqueue(tasks.resolve(t.id), config.load())
        got = dict(heads(t))
        self.assertEqual(got[f"task finish {t.id}"], want)
        self.assertEqual(got[f"merge enqueue {t.id}"], want4)
        text = tasks.resolve(t.id).read("decisions.md")
        self.assertIn(f"task finish {t.id}\n{want}\ncommit=no; merged=no; queue=-\n", text)
        self.assertIn(f"merge enqueue {t.id}\n{want4}\nqueue=repo; position=1\n", text)

    def test_g11f_pane_attr_req_history_of_factory_ops(self):
        with self.in_pane(5):
            rid = self.experiment(rule=False)
            self.ok("req", "cancel", rid, "--why", "not needed any more")
            self.ok("req", "ack", rid, "--none", "--why", "nothing to act on")
        r = store.read_req(rid)
        name = termlaunch.repo_name(os.path.realpath(self.repo))
        rows = {h["why"]: h.get("pane") for h in r["history"]}
        self.assertEqual((rows["req new"], rows["not needed any more"], r["ack"]["pane"]), (f"{name}:5",) * 3)
        rid2 = self.experiment(question="Is old slower?", rule=False)
        self.assertEqual(store.read_req(rid2)["history"][0]["pane"], "-")
