# -*- coding: utf-8 -*-
"""The token audit's follow-up task belongs to its repo's orchestrator (test_token_audit_followup_not_started_*,
test_token_audit_followup_owner_*): `tick` creates it `held` (no job, never started by tick), one attention item
`audit-followup:<repo key>` shows it in tick / watch / board / runs.json until it starts, finishes or is abandoned, and
the orchestrator skill says whose it is. Real `create_task` / `task continue` with the fake beacon, hermetic."""
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eureka_tasks import EurekaBase  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import (cli_board, cli_watch, config, jobs, orch_tasks, orchestrator, tasks,  # noqa: E402
                      webruns)
from ccbridge_tokaudit import tokaudit_state as state, tokaudit_tick, tokaudit_worker  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
AUDIT_MD = """# audit
## Findings
- peak_ctx: 160000
## Safe changes
### claude_md_map
Kind: safe-auto
File: CLAUDE.md
Change: add a map row for src/a.py
Verify: none
## Ask Ve
## Not worth it
"""


class HeldBase(EurekaBase):
    def setUp(self):
        super().setUp()
        self.top = os.path.realpath(str(self.repo))
        self.key = state.repo_key(self.top)
        p = mock.patch.object(tokaudit_tick.policy, "default_alerts", lambda cfg: {})
        p.start()
        self.addCleanup(p.stop)

    def written(self):
        """An audit of the repo whose worker wrote audit.md: the next tick makes the follow-up task."""
        d = state.root() / self.key / "s1"
        d.mkdir(parents=True)
        (d / "audit.md").write_text(AUDIT_MD)
        st = state.load(self.key, self.top)
        a = {"stamp": "s1", "started": time.time() - 600, "signals": ["peak_ctx"], "job": "j-x", "status": "running"}
        st.setdefault("audits", []).append(a)
        tokaudit_worker.finish(st, a)
        state.save(st)

    def tick(self):
        return orchestrator.tick_items(config.load(), window=False)

    def held(self):
        self.written()
        self.tick()
        (t,) = [t for t in tasks.all_tasks() if t.data.get("token_audit") == self.key]
        self.assertEqual(t.status(), "held")
        return t

    def mine(self, items):
        return [i for i in items if i["id"].startswith("audit-followup:")]

    def watch(self, *task_ids):
        lines = []
        cli_watch.watch(config.load(), task_ids, rounds=2, interval=0, window=False, out=lines.append,
                        sleep=lambda s: None)
        return [ln for ln in lines if "apply safe changes waiting" in ln]


class TestNotStarted(HeldBase):
    def test_token_audit_followup_not_started_by_tick(self):
        t = self.held()
        self.assertTrue(t.data["worktree"])
        self.assertTrue(os.path.isdir(t.data["workdir"]))
        for _ in range(3):                               # free slots, and still nobody starts it
            text, _items = self.tick()
            self.assertNotIn("started queued", text)
        self.assertEqual((t.status(), t.jobs, jobs.all_jobs()), ("held", [], []))
        self.assertIn(f"follow-up task {t.id} open",     # the policy still sees it as the repo's open follow-up
                      tokaudit_tick.policy.blocked(state.load(self.key, self.top), time.time(), config.load()))
        self.assertIn(f"`ccbridge task continue {t.id}`", self.ok("task", "show", t.id))

    def test_token_audit_followup_not_started_with_full_slots_is_not_queued(self):
        self.written()
        orchestrator.tick_items(dict(config.load(), max_parallel=0), window=False)
        (t,) = tasks.all_tasks()
        self.assertEqual(t.status(), "held")
        self.tick()                                      # a slot is free now: a queued task would start here
        self.assertEqual((t.status(), t.jobs), ("held", []))

    def test_token_audit_followup_not_started_until_task_continue(self):
        t = self.held()
        self.ok("task", "continue", t.id, "--no-window")
        self.assertEqual(len(t.jobs), 1)
        self.assertNotEqual(t.status(), "held")
        self.assertEqual(self.settle(t).data["status"], "active")

    def test_token_audit_followup_not_started_continue_without_a_slot_queues_then_tick_starts(self):
        t = self.held()
        job, _ = orchestrator.continue_task(t, dict(config.load(), max_parallel=0), window=False)
        self.assertIsNone(job)
        self.assertEqual(t.status(), "queued")           # the explicit start happened: tick may start it now
        self.tick()
        self.assertEqual(len(t.jobs), 1)
        self.settle(t)

    def test_token_audit_followup_not_started_old_queued_task_still_starts(self):
        """A follow-up the old code created queued (no migration): tick starts it, no held item."""
        t, _ = orchestrator.create_task(dict(config.load(), max_parallel=0), self.top, tokaudit_worker.TITLE, "spec",
                                        "- [ ] P1 x\n", worktree_mode="yes", window=False,
                                        extra={"token_audit": self.key})
        self.assertEqual(t.status(), "queued")
        _, items = self.tick()
        self.assertEqual((len(t.jobs), self.mine(items)), (1, []))
        self.settle(t)


class TestOwner(HeldBase):
    def test_token_audit_followup_owner_one_item_in_tick_watch_board(self):
        t = self.held()
        _, items = self.tick()
        (i,) = [i for i in items if t.id in i["attention"] or i["id"] == t.id]        # one item, not two
        self.assertEqual(i["id"], f"audit-followup:{self.key}")
        self.assertIn(f"token audit: apply safe changes waiting for this repo's orchestrator: {t.id}", i["attention"])
        old = cli_board._tick_baseline(config.load())    # `tick --wait`: not fresh while nothing changes
        self.assertEqual(set(i["signals"]) - old[i["id"]], set())
        text, needs = orchestrator.board(config.load())
        self.assertTrue(needs)
        self.assertEqual(text.count("apply safe changes waiting"), 1)
        (line,) = self.watch()                           # once per watch process
        self.assertIn(t.id, line)
        (n,) = webruns.runs_doc(config.load()["beacon_runs"])["needs"]
        self.assertEqual((n["run"], n["who"], n["kind"]), (t.id, "orchestrator", "audit_followup"))
        self.assertIn("task continue", n["text"])

    def test_token_audit_followup_owner_gone_once_started(self):
        t = self.held()
        self.ok("task", "continue", t.id, "--no-window")
        self.assertEqual(self.mine(self.tick()[1]), [])
        self.settle(t)
        self.assertEqual(self.mine(self.tick()[1]), [])

    def test_token_audit_followup_owner_gone_once_queued_abandoned_or_finished(self):
        t = self.held()
        for st in ("queued", "done"):
            t.update(status=st)
            self.assertEqual(self.mine(orchestrator.board_items(config.load())[1]), [], st)
        t.update(status="held")
        self.assertEqual(len(self.mine(orchestrator.board_items(config.load())[1])), 1)
        self.ok("task", "abandon", t.id, "--why", "not wanted in this repo")
        self.assertEqual(self.mine(self.tick()[1]), [])
        self.assertEqual(state.load(self.key, self.top)["audits"][0]["outcome"], "abandoned")

    def test_token_audit_followup_owner_stays_after_a_refused_start(self):
        t = self.held()
        with mock.patch.object(orch_tasks, "_new_task_job", side_effect=orchestrator.OrchestratorError("refused")):
            with self.assertRaises(orchestrator.OrchestratorError):
                orchestrator.continue_task(t, config.load(), window=False)
        self.assertEqual(len(self.mine(self.tick()[1])), 1)

    def test_token_audit_followup_owner_shown_with_audits_off(self):
        self.held()
        cfg = dict(config.load(), token_audit=False)
        self.assertEqual(len(self.mine(orchestrator.board_items(cfg)[1])), 1)

    def test_token_audit_followup_owner_filtered_watch_shows_only_its_repo(self):
        """An orchestrator watches its own task ids only: it still sees its repo's follow-up, never another repo's."""
        other = self.tmp / "other"
        other.mkdir()
        git("init", "-q", "-b", "main", cwd=other)
        git("commit", "-q", "--allow-empty", "-m", "init", cwd=other)
        t = self.held()
        mine = tasks.new_task("my work", repo=self.top, mode="beacon")
        theirs = tasks.new_task("their work", repo=os.path.realpath(str(other)), mode="beacon")
        (line,) = self.watch(mine.id)
        self.assertIn(t.id, line)
        self.assertEqual(self.watch(theirs.id), [])

    def test_token_audit_followup_owner_ids_distinct_per_repo(self):
        for k in ("k1", "k2"):
            tasks.new_task("x", repo=f"/r/{k}/same", mode="beacon", token_audit=k).update(status="held")
        self.assertEqual([i["id"] for i in self.mine(orchestrator.board_items(config.load())[1])],
                         ["audit-followup:k1", "audit-followup:k2"])

    def test_token_audit_followup_owner_in_the_skill_and_docs(self):
        rules = ROOT / "ccbridge" / "orchestrator_rules"
        skill = " ".join((rules / "plugin/skills/ccbridge-orchestrate/SKILL.md").read_text().split())
        for part in ("A token-audit follow-up task of your repo is yours", "only CLAUDE.md / docs / rules / config text",
                     "start it with `task continue`, verify and finish it like any task; Ask-Ve items wait for Ve."):
            self.assertIn(part, skill)
        for p in ("README.md", "plugins/tokaudit/README.md"):
            self.assertIn("audit-followup:<", (ROOT / p).read_text(), p)


if __name__ == "__main__":
    unittest.main()
