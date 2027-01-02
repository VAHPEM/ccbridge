# -*- coding: utf-8 -*-
"""Tasks that a rule merges, or does not and says why: for the scenarios of the part `merge` (docs/core/spec/merge.md, "Into the queue")."""
import reviews
from batches import CONFIG, folder
from merges import landed
from world import until

RULE = dict(CONFIG, next_step="all", auto_round_grace=0, review_risk_paths={"repo": ["risky/**"]})
BIG = {"big.py": "x\n" * 150}           # enough lines to need a review


def unwired(w, t):
    """Takes the stand-in's rules out of the worktree: their marks are not those of the real program, so they would count as the task's own change."""
    w.path(folder(w, t) + "/CLAUDE.md").unlink()


def proven(w, title, *options, check="test -e proof.txt", files=BIG, env=None, allow=()):
    """A finished task whose one problem has a check that was red before the work; what the check wants comes with the work."""
    t, _ = w.new(title, "--worktree", "yes", *options, env={"FAKE_BEACON_FILE": title + ".txt", **(env or {})})
    w.working(t)
    if check:
        w.cc("problem", "set-verify", t, "P1", check, "--why", "the scenario wants this check", *allow)
        w.write(folder(w, t) + "/proof.txt", "done\n")
    for name, text in files.items():
        w.write(f"{folder(w, t)}/{name}", text)
    unwired(w, t)
    w.let_go(t)
    w.ended(t)
    return t


def reviewed(w, t, *found):
    """The review that the rule starts comes back with these findings -> its id."""
    until(lambda: w.tick() and reviews.of(w, t), "the rule starts a review")
    r = reviews.of(w, t)[-1]
    w.working(r)
    reviews.back(w, r, *found)
    return r


def waits(w, t, title):
    """Looks at the task until nothing more changes; the rule has not merged it -> the reason the task tells."""
    for _ in range(3):
        w.tick()
    assert f" {t}: merge_" not in w.cc("merge", "status").out and not landed(w, title), "the rule merged it"
    return " ".join(ln for ln in w.cc("task", "show", t).out.splitlines() if ln.startswith("next:"))


def lands(w, t, title):
    """The rule merges the task; when it does not, the error holds the reason the task tells."""
    try:
        until(lambda: w.tick() and landed(w, title), f"the rule merges {title}")
    except AssertionError as e:
        raise AssertionError(w.cc("task", "show", t, code=None).out[:1500] + str(e)) from None
