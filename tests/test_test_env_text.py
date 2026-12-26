# -*- coding: utf-8 -*-
"""A worker and a reviewer of a repository in config `test_env` are told of `ccbridge test`; every other text is as without it."""
import json
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eureka_tasks import EurekaBase  # noqa: E402
from test_review_loop import ReviewBase  # noqa: E402

from ccbridge import config, contract, rulepack, testenv_broker  # noqa: E402

SENTENCE = contract.TEST_ENV_RULE


class TestEnvText(EurekaBase):
    def setUp(self):
        super().setUp()
        self.linux = mock.patch.object(testenv_broker.sys, "platform", "linux")     # `_wanted`: the broker is Linux's
        self.linux.start()
        self.addCleanup(self.linux.stop)

    def cfg(self, *names):
        (self.home / "config.json").write_text(json.dumps({"test_env": list(names)}))

    def made(self):
        self.new()
        t = self.newest()
        self.wait_ended(t)
        return t

    def prompt(self, t):
        return t.last_job.p("append_prompt.txt").read_text()

    def plain(self, t, **more):
        return contract.beacon_prompt(t.id, t.read("spec.md"), node=contract.task_node(t.data), **more)

    def test_env_text_sentence(self):
        self.assertLessEqual(len(SENTENCE.split()), 45)
        for want in ("`ccbridge test -- <command>`", "`ccbridge test -- python -m pytest -q tests/test_x.py`", "network",
                     "`tests/container/`", "`inputs`", "after merge", "ledger"):
            self.assertIn(want, SENTENCE)
        for node in ("builder", "small", "reviewer"):
            without = contract.beacon_prompt("t1", "s", node=node, note="n")
            with_it = contract.beacon_prompt("t1", "s", node=node, note="n", testenv=True)
            self.assertEqual(with_it.replace(f"\n\n{SENTENCE}", ""), without)
            self.assertEqual(with_it.count(SENTENCE), 1)

    def test_env_text_worker_in_and_not_in(self):
        self.cfg("elsewhere")
        t = self.made()
        self.assertEqual(self.prompt(t), self.plain(t))         # not in: to the byte
        self.cfg(Path(t.data["repo"]).name)
        t = self.made()
        self.assertEqual(self.prompt(t), self.plain(t, testenv=True))

    def test_env_text_excluded_kinds_and_platform(self):
        self.cfg()
        t = self.made()
        self.cfg(Path(t.data["repo"]).name)
        cfg, d = config.load(), dict(t.data)
        self.assertTrue(testenv_broker.told(cfg, d))
        for kind in ({"mast": True}, {"allow_labhand": True}, {"untrusted": True}, {"mast_auto": {"reasons": ["x"]}}):
            self.assertFalse(testenv_broker.told(cfg, dict(d, **kind)), kind)
        self.assertFalse(testenv_broker.told(cfg, dict(d, workdir=str(self.tmp / "gone"))))
        self.assertFalse(testenv_broker.told(cfg, dict(d, workdir=None)))
        self.assertFalse(testenv_broker.told(dict(cfg, test_env=[]), d))
        with mock.patch.object(testenv_broker.sys, "platform", "darwin"):
            self.assertFalse(testenv_broker.told(cfg, d))

    def test_env_text_reviewer_by_the_reviewed_tree(self):
        self.cfg()
        impl = self.made()
        self.cfg(Path(impl.data["repo"]).name)
        cfg = config.load()
        review = {"review_of": impl.id, "workdir": str(self.tmp)}       # its own folder is not the tree it tests
        self.assertTrue(testenv_broker.told(cfg, review))
        self.assertFalse(testenv_broker.told(cfg, dict(review, review_of="t-none")))
        impl.update(untrusted=True)
        self.assertFalse(testenv_broker.told(cfg, review))

    def test_env_text_rules(self):
        for node in ("orchestrator", "app"):
            plan, merge = rulepack.card(node, "spec"), rulepack.card(node, "merge")
            self.assertIn("verifies use `ccbridge test -- ...`", plan)
            for want in ("`ccbridge test --repo <worktree>`", "`--env-from-tree`"):
                self.assertIn(want, merge)
            for line in (plan + "\n" + merge).splitlines():
                if "test_env" in line:
                    self.assertLessEqual(len(line.split()), 40, line)
        self.assertEqual([f for f in rulepack.check() if "cap" in f], [])


class TestEnvTextReview(ReviewBase):
    def test_env_text_reviewer_session(self):
        """A real `review new`: the reviewer's prompt holds the sentence, once, for the reviewed task's repository."""
        impl = self.settled_task()
        (self.home / "config.json").write_text(json.dumps({"test_env": [Path(impl.data["repo"]).name]}))
        rev, _p = self.review_new(impl)
        rev = self.settle(rev)
        text = rev.last_job.p("append_prompt.txt").read_text()
        self.assertEqual(text.count(SENTENCE), 1)
        self.assertEqual(text.replace(f"\n\n{SENTENCE}", ""),
                         contract.beacon_prompt(rev.id, rev.read("spec.md"), node=contract.task_node(rev.data)))
