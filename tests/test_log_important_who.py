# -*- coding: utf-8 -*-
"""The Claude stream's default view (logread.query / weblogs): only important rows unless `all=1` (old kind-less
rows and warn / error rows kept, progress hidden and counted in "hidden_progress"), paging and filters on the
filtered set; every row's readable `who` (logwho) from the task dossier, cached per request."""
import json
import unittest
from unittest import mock

import pytest
from term_helpers import ServerBase

from ccbridge import config, logread, logs, logwho
from test_log_write_cli import home, repo  # noqa: F401  (fixtures)

CFG = {"log_max_per_min": 100000, "log_max_day_bytes": 50_000_000, "log_keep_days": 14}


def put(repo, msg, kind=None, level="info", by="shell"):
    logs.write(msg, repo=str(repo), cfg=CFG, by=by, level=level, kind=kind)


def q(repo, **kw):
    return logread.query("claude", logs.repo_key(str(repo)), **kw)


def test_log_important_default_hides_progress(home, repo):
    put(repo, "old line")                                    # no kind: an old line, kept
    put(repo, "chatter one", kind="progress")
    put(repo, "it broke", kind="progress", level="warn")     # warn: kept
    put(repo, "merged", kind="merge")
    put(repo, "chose B", kind="decision")
    put(repo, "chatter two", kind="progress")
    put(repo, "failed", kind="progress", level="error")      # error: kept
    out = q(repo)
    assert [r["msg"] for r in out["lines"]] == ["failed", "chose B", "merged", "it broke", "old line"]
    assert out["hidden_progress"] == 2 and out["total"] == 5 and out["hidden"] == 0
    full = q(repo, all_rows=True)
    assert len(full["lines"]) == 7 and full["hidden_progress"] == 0
    assert "kind" not in full["lines"][-1] and full["lines"][0]["kind"] == "progress"


def test_log_important_paging_on_filtered_set(home, repo):
    for i in range(130):
        put(repo, f"m{i}", kind="milestone" if i % 2 else "progress")
    p1, p2 = q(repo), q(repo, number=2)
    assert p1["total"] == 65 and p1["pages"] == 2 and p1["hidden_progress"] == 65
    assert len(p1["lines"]) == 50 and len(p2["lines"]) == 15
    assert p1["lines"][0]["msg"] == "m129" and p2["lines"][-1]["msg"] == "m1"
    p2b = q(repo, number=2, cursor=p1["start"])
    assert [r["msg"] for r in p2b["lines"]] == [r["msg"] for r in p2["lines"]]
    allp = q(repo, all_rows=True)
    assert allp["total"] == 130 and allp["pages"] == 3


def test_log_important_filters_and_long(home, repo):
    put(repo, "alpha merged", kind="merge")
    put(repo, "alpha progress", kind="progress")
    put(repo, "beta decision", kind="decision", level="warn")
    assert [r["msg"] for r in q(repo, q="alpha")["lines"]] == ["alpha merged"]
    assert q(repo, q="alpha")["hidden_progress"] == 1
    assert [r["msg"] for r in q(repo, q="alpha", all_rows=True)["lines"]] == ["alpha progress", "alpha merged"]
    assert [r["msg"] for r in q(repo, level="warn")["lines"]] == ["beta decision"]
    d = home / "logs" / logs.repo_key(str(repo))
    f = next(d.glob("*.jsonl"))
    with open(f, "a") as fh:                                 # an over-long progress line counts once, as long
        fh.write(json.dumps({"at": "2026-12-10T10:00:00+00:00", "repo": str(repo), "level": "info", "source": "c",
                             "msg": "x" * 300, "by": "shell", "kind": "progress"}) + "\n")
    out = q(repo)
    assert out["hidden"] == 1 and out["hidden_progress"] == 1
    assert q(repo, long=True)["hidden_progress"] == 2
    assert q(repo, long=True, all_rows=True)["total"] == 4


class TestLogImportantApi(ServerBase):
    def setUp(self):
        super().setUp()
        put(self.repo, "merged", kind="merge")
        put(self.repo, "chatter", kind="progress")
        self.page = f"/api/term/logs/claude/{logs.repo_key(str(self.repo))}"

    def get(self, path):
        return self.req(path, "GET", headers={"Cookie": self.cookie})

    def test_log_important_api_all_param(self):
        st, _h, b = self.get(self.page)
        doc = json.loads(b)
        self.assertEqual((st, [r["msg"] for r in doc["lines"]], doc["hidden_progress"]), (200, ["merged"], 1))
        st, _h, b = self.get(self.page + "?all=1")
        self.assertEqual((st, len(json.loads(b)["lines"])), (200, 2))
        st, _h, b = self.get(self.page + "?all=0&long=1")
        self.assertEqual((st, len(json.loads(b)["lines"])), (200, 1))
        for bad in ("?all=2", "?all=yes", "?all=1&all=11"):
            self.assertEqual(self.get(self.page + bad)[0], 400, bad)


def dossier(home, tid, **data):
    d = home / "tasks" / tid
    d.mkdir(parents=True)
    (d / "task.json").write_text(json.dumps(data))


def test_log_who_names(home):
    dossier(home, "t1210-170641-w2-t3-merge-queue-surviv", title="W2-T3: merge queue survives a restart")
    dossier(home, "t1210-192556-review-t1210-091740-orch", title="Review t1210-091740 orchestrators",
            review_of="t1210-091740-orchestrators-know-each")
    dossier(home, "t1210-100000-quiet-check", title="Quiet check", review_of="t1210-000000-x")
    dossier(home, "t1210-100001-long-one", title="A" * 80)
    assert config.tasks_dir() == home / "tasks"
    w = logwho.who
    assert w("t1210-170641-w2-t3-merge-queue-surviv/j-abc") == "Worker · W2-T3: merge queue survives a restart"
    assert w("t1210-170641-w2-t3-merge-queue-surviv") == "Worker · W2-T3: merge queue survives a restart"
    assert w("t1210-192556-review-t1210-091740-orch/j1") == "Reviewer · Review t1210-091740 orchestrators"
    assert w("t1210-100000-quiet-check/j") == "Reviewer · Quiet check"
    assert w("t1210-100001-long-one/j") == "Worker · " + "A" * 59 + "…"
    assert w("t1210-120000-restore-panes-after/j9") == "Worker · restore panes after"     # no dossier
    assert w("pane 7") == "Eureka" and w("pane 1") == "Orchestrator pane 1" and w("pane 12") == "Orchestrator pane 12"
    assert w("shell") == "Shell" and w("worker") == "worker" and w("job j-1") == "job j-1"
    assert w("t1210-120000-../../etc/j") == "t1210-120000-../../etc/j"                     # never a path


def test_log_who_title_starting_review_without_review_of(home):
    dossier(home, "t1210-100002-review-x", title="review of the merge queue")
    assert logwho.who("t1210-100002-review-x/j") == "Reviewer · review of the merge queue"


def test_log_who_one_read_per_task_per_request(home, repo):
    dossier(home, "t1210-170641-w2-t3", title="Merge queue survives a restart")
    for i in range(40):
        put(repo, f"m{i}", kind="merge", by=f"t1210-170641-w2-t3/j{i % 4}")
    put(repo, "from a pane", kind="decision", by="pane 2")
    real, n = logwho._task, []
    with mock.patch.object(logwho, "_task", side_effect=lambda *a: n.append(a) or real(*a)):
        out = q(repo)
    assert len(n) == 1
    assert out["lines"][0]["who"] == "Orchestrator pane 2"
    assert {r["who"] for r in out["lines"][1:]} == {"Worker · Merge queue survives a restart"}
    assert out["lines"][1]["by"] == "t1210-170641-w2-t3/j3"


def test_log_who_no_dossier_reads_outside_a_page(home, repo):
    dossier(home, "t1210-170641-w2-t3", title="Merge queue survives a restart")
    for i in range(20):
        put(repo, f"m{i}", kind="merge", by=f"t1210-170641-w2-t3/j{i}")
    with mock.patch.object(logwho, "_task", side_effect=AssertionError("dossier read")):
        assert logread.index()["streams"][0]["repos"][0]["today"] == 20
        assert "who" not in logread.claude_row(json.dumps({"by": "t1210-170641-w2-t3/j1"}).encode())


def test_log_who_filter_matches_who_or_by(home, repo):
    dossier(home, "t1210-170641-w2-t3", title="Merge queue survives a restart")
    put(repo, "from the worker", kind="merge", by="t1210-170641-w2-t3/j1")
    put(repo, "from eureka", kind="decision", by="pane 7")
    assert [r["msg"] for r in q(repo, by="merge queue survives")["lines"]] == ["from the worker"]
    assert [r["msg"] for r in q(repo, by="w2-t3")["lines"]] == ["from the worker"]
    assert [r["msg"] for r in q(repo, by="eureka")["lines"]] == ["from eureka"]
    assert [r["msg"] for r in q(repo, by="pane 7")["lines"]] == ["from eureka"]


if __name__ == "__main__":
    unittest.main()
