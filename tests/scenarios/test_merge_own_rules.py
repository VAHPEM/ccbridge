# -*- coding: utf-8 -*-
"""A task's own change does not decide how it is judged, and a person merges only where they may (docs/core/spec/merge.md, MERGE-37 and 38)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import batches  # noqa: E402
import clicks  # noqa: E402
import reviews  # noqa: E402
import world  # noqa: E402
from batches import over, rev, suite, told  # noqa: E402
from byrule import RULE, proven  # noqa: E402
from marks import checks  # noqa: E402
from merges import landed  # noqa: E402
from test_merge_persons import theirs  # noqa: E402
from world import REPO, until  # noqa: E402

RULES = """---
review_risk_paths: ["risky/**"]
merge_suite: "/bin/sh suite.sh --all"
---
The repository's own settings.
"""


@checks("MERGE-37")
def test_a_change_of_the_repositorys_rules_does_not_judge_itself():
    with world.World(config=dict(RULE, review_risk_paths={}, merge_suite={}, max_parallel=6)) as w:
        suite(w, **{"WORKFLOW.md": RULES})
        plain = proven(w, "Plain", files={})
        for _ in range(3):
            w.tick()
        assert not reviews.of(w, plain), "a small change needs no review: the others below would show nothing"
        looser = proven(w, "Looser", files={"risky/a.txt": "one line\n", "WORKFLOW.md": RULES.replace('"risky/**"', "")})
        rules = proven(w, "Rules", files={"WORKFLOW.md": RULES + "One more line.\n"})
        for t, title in ((looser, "Looser"), (rules, "Rules")):
            until(lambda t=t: w.tick() and reviews.of(w, t), f"{title} gets a review")
            assert not landed(w, title)
        suite_off = proven(w, "Nosuite", files={"WORKFLOW.md": RULES.replace("/bin/sh suite.sh --all", "true"), "tests/test_bad.sh": "exit 1\n"})
        main = rev(w)
        w.cc("verify-all", suite_off)
        w.cc("review", "skip", suite_off, "--why", "the scenario looks at the suite")
        w.cc("merge", "enqueue", suite_off)
        over(w)
        assert rev(w) == main and "test_bad.sh" in " ".join(told(w, suite_off)), told(w, suite_off)


@checks("MERGE-38")
def test_a_second_persons_work_lands_only_with_the_approval():
    with world.World(config=dict(clicks.CLICKS, max_parallel=4)) as w:
        suite(w)
        bo = w.person("bo", slots=2)
        t = theirs(w, bo, "Bo1")
        w.write(f"{batches.folder(w, t)}/risky/a.txt", "theirs\n")
        main = rev(w)
        bo.cc("merge", "enqueue", t)
        clicks.parked(w, t)
        assert rev(w) == main, "it landed without the administrator's approval"
        clicks.approve(w, t)
        until(lambda: (bo.tick(), landed(w, "Bo1"))[1], "the approved work lands")


@checks("MERGE-38")
def test_work_in_a_private_repository_of_another_person_is_refused():
    with world.World(config=dict(batches.CONFIG, max_parallel=4)) as w:
        suite(w)
        mine, bo = batches.ready(w, "Alpha"), w.person("bo", slots=2)
        w.sql("UPDATE repos SET person = 've'")
        main = rev(w)
        for words in (bo.words("Bo1", "--worktree", "yes", repo=REPO), ["merge", "enqueue", mine], ["task", "finish", mine]):
            r = bo.cc(*words, code=None)
            assert r.code in (1, 2), f"{words[:2]}: {r}"
        assert rev(w) == main and mine not in w.cc("merge", "status").out
