# -*- coding: utf-8 -*-
"""The token audit's state after `ccbridge repo rename` (`tokaudit_state.placed`): the cooldown, the automatic switch-off
and a measurement under way go on under the new path. Hermetic (`AliasBase`); no audit worker is started."""
import fcntl
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_termalias import AliasBase  # noqa: E402

from ccbridge import config, ext, jobs, resources, termalias  # noqa: E402
from ccbridge_tokaudit import (tokaudit_policy as policy, tokaudit_state as state, tokaudit_tick,  # noqa: E402
                               tokaudit_worker)


class TestRenameAudit(AliasBase):
    def st(self, path):
        return state.load(state.repo_key(path), path)

    def exists(self, path):
        return state.state_path(state.repo_key(path)).exists()

    def put(self, path, *audits, **fields):
        """The state of `path` with `audits` added and `fields` set."""
        st = dict(self.st(path), **fields)
        st["audits"] += audits
        state.save(st)

    def audit(self, stamp, **d):
        return dict({"stamp": stamp, "started": time.time(), "status": "closed", "signals": ["s"], "job": "j-" + stamp}, **d)

    def off(self, path):
        return {"ts": time.time(), "reason": f"2 audits: `ccbridge audit reset {path}` turns it back on"}

    def rename(self, path, name):
        time.sleep(0.02)
        out = super().rename(path, name)
        time.sleep(0.02)
        return out

    def gate(self, path):
        st = self.st(path)
        return policy.worker_gate({}, st, state.all_states(), time.time())

    def test_rename_audit_cooldown_and_auto_off_follow(self):
        self.put(self.x, self.audit("a"), note="n", alert_since=time.time() - 60, alert_kinds=["burn"],
                 last_check=time.time())
        y = self.rename(self.x, "y")
        self.assertIn("cooldown", self.gate(y))
        self.assertEqual([self.st(y)[k] for k in ("repo", "note", "alert_kinds")], [y, "n", ["burn"]])
        self.assertFalse(self.exists(self.x))
        self.put(y, auto_off=self.off(y))
        z = self.rename(y, "z")                             # a chain
        self.assertEqual(policy.blocked(self.st(z), time.time(), {}),
                         f"auto_off: 2 audits: `ccbridge audit reset {z}` turns it back on")
        self.assertEqual(self.rename(z, "new-repository"), self.x)                                   # and back
        self.assertEqual([st["repo"] for st in state.all_states()], [self.x])
        self.assertTrue(self.st(self.x)["auto_off"])
        self.assertIn("cooldown", self.gate(self.x))

    def test_rename_audit_next_repo_at_the_old_path_starts_fresh(self):
        self.put(self.x, self.audit("a"), auto_off=self.off(self.x))
        y = self.rename(self.x, "y")
        self.new()
        self.assertEqual((policy.blocked(self.st(self.x), time.time(), {}), self.gate(self.x)), ("", ""))
        self.put(self.x, self.audit("b"))
        with state.held():
            pass
        self.assertEqual([[a["stamp"] for a in self.st(p)["audits"]] for p in (self.x, y)], [["b"], ["a"]])

    def test_rename_audit_state_of_a_deleted_namesake(self):
        """What a deleted repo left at the new path rules nothing there; its follow-up stays out of the alerts. What one
        left at the old path stays there."""
        y = str(self.work / "y")
        self.put(y, self.audit("dead", task="t-dead", ask_ve=["q"]), auto_off=self.off(y), note="dead", pending_worker={
            "stamp": "p", "ts": time.time(), "signals": ["s"], "new": ["s"], "md": "/m"})
        self.put(self.x, self.audit("old", started=time.time() - 9000))
        self.put(self.x, self.audit("mine"))
        self.rename(self.x, "y")
        st = self.st(y)
        self.assertEqual(([a["stamp"] for a in st["audits"]], st["auto_off"], st["pending_worker"], st["note"]),
                         (["mine"], None, None, ""))
        self.assertIn("t-dead", state.excluded())
        self.assertEqual([a["stamp"] for a in self.st(self.x)["audits"]], ["old"])
        self.assertEqual(tokaudit_tick.board_info(y, {})["ask_ve"], 0)

    def test_rename_audit_killed_or_busy_is_done_by_the_next_lock(self):
        self.put(self.x, self.audit("a", ask_ve=["q"]), auto_off=self.off(self.x))
        with state.held():                                  # a tick works on the audits: the rename does not wait for it
            y = self.rename(self.x, "y")
            self.assertTrue(self.exists(self.x))
            before = tokaudit_tick.board_info(y, {})        # the board shows it all the same
            self.assertIsNone(tokaudit_tick.board_info(self.x, {}))
        self.assertEqual((before["ask_ve"], y in before["auto_off"]), (1, True))
        tokaudit_tick.tick_step(dict(config.load()), alerts=lambda c: {y: ["burn"]})
        self.assertEqual((self.exists(self.x), policy.blocked(self.st(y), time.time(), {})[:8]), (False, "auto_off"))
        after = tokaudit_tick.board_info(y, {})
        self.assertEqual({**after, "cooldown_left_s": 0}, {**before, "cooldown_left_s": 0})

    def test_rename_audit_of_a_rename_before_this_version(self):
        """Both paths have a state: all audits, of the rest the later; a reset under the new path holds. A crash between
        the two writes doubles nothing."""
        self.put(self.x, self.audit("a"), auto_off=self.off(self.x), last_analysis={"ts": time.time(), "signals": ["1"]})
        with mock.patch.object(ext.tokaudit(), "follow"):
            y = self.rename(self.x, "y")
        self.put(y, self.audit("b"), resets=[{"ts": time.time(), "was": None}], note="reset",
                 last_analysis={"ts": time.time(), "signals": ["2"]})
        with mock.patch.object(state.os, "unlink", side_effect=OSError("full")), state.held():
            pass
        self.assertTrue(self.exists(self.x))
        with state.held():
            pass
        st = self.st(y)
        self.assertEqual(([a["stamp"] for a in st["audits"]], st["auto_off"], st["last_analysis"]["signals"], st["note"]),
                         (["a", "b"], None, ["2"], "reset"))
        self.assertFalse(self.exists(self.x))

    def test_rename_audit_crash_between_the_writes(self):
        self.put(self.x, self.audit("a"), self.audit("old", started=time.time() - 9000), auto_off=self.off(self.x))
        real, done = state.save, []

        def save(st):
            if done:
                raise OSError("died")
            done.append(st["repo"])
            real(st)
        with mock.patch.object(state, "save", save):
            y = self.rename(self.x, "y")
        self.assertEqual(done, [y])                         # the one that gains first: nothing is ever in neither
        with state.held():
            pass
        self.assertEqual([[a["stamp"] for a in self.st(p)["audits"]] for p in (self.x, y)], [["old"], ["a"]])
        self.assertTrue(self.st(y)["auto_off"])

    def test_rename_audit_running_worker_ends_in_its_folder(self):
        self.put(self.x, self.audit("a", status="running"))
        d = state.root() / state.repo_key(self.x) / "a"
        d.mkdir(parents=True)
        y = self.rename(self.x, "y")
        (d / "audit.md").write_text("## Findings\n\n- one\n")
        a = self.st(y)["audits"][0]
        self.assertIn("audit.md written", tokaudit_worker.finish(self.st(y), a))
        self.assertEqual(a["findings"], 1)

    def test_rename_audit_measures_jobs_of_both_names(self):
        def job(path):
            j = jobs.new_job("w", "claude", cwd=path)
            j.update(status="done", ended_ts=time.time())
            return j.id
        self.run_at("t-a", self.x)
        ids = [job(self.x)]
        j = jobs.new_job("w", "claude", cwd="/elsewhere", task="t-a")
        j.update(status="done", ended_ts=time.time())
        y = self.rename(self.x, "y")
        ids += [j.id, job(y)]
        self.new()
        other = job(self.x)
        self.assertEqual([j.id for j in policy.repo_jobs(y, ())], ids)
        self.assertEqual([j.id for j in policy.repo_jobs(self.x, ())], [other])

    def test_rename_audit_lock_order_and_no_folder(self):
        """A tick takes the start lock inside the audits lock, so the rename must not hold it there."""
        self.rename(self.x, "y")
        self.assertFalse(state.root().exists())             # no audits: none made
        self.x = self.new()
        self.put(self.x, self.audit("a"))
        real, free = state.follow, []

        def follow():
            with open(resources.lock_path()) as f:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(True)
            real()
        with mock.patch.object(ext.tokaudit(), "follow", follow):
            z = self.rename(self.x, "z")
        self.assertEqual((free, self.exists(z)), ([True], True))
        with mock.patch.object(state, "_settle", side_effect=KeyboardInterrupt):
            self.rename(z, "zz")                            # a Ctrl-C there: the rename is done
        self.assertTrue(os.path.isdir(self.work / "zz"))


if __name__ == "__main__":
    unittest.main()
