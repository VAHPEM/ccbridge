# -*- coding: utf-8 -*-
"""A merge a scenario holds by its tests: shared by the scenarios of several parts."""
import world
from world import until

CONFIG = {"merge_queue": {"repo": True}, "merge_suite": {"repo": "/bin/sh suite.sh"}}
GATES = world.REPO + "/.git/gates"      # the box of a batch's tests shows them the repository's `.git`, for reading, and nothing else of the world
# The repository's tests: for each held task whose file is in the tree under test they say on their output that they run, and wait for the scenario's
# answer. It is not in the batch's own folder, which is cleared when the batch is tested again: whatever folder and number it has then, it finds the
# answer it was given, and the next batch waits for its own.
SUITE = f"""[ -d {GATES} ] || {{ echo "the gates are hidden"; exit 9; }}
for gate in {GATES}/*/; do
  title=$(basename "$gate")
  [ -e "$title.txt" ] || continue
  echo "held: $title"
  while [ ! -e "$gate/answer" ]; do sleep 0.05; done
  code=$(cat "$gate/answer")
  [ "$code" = 0 ] || exit "$code"
done
"""


class Gate:
    """What the tests of a task's batch wait for."""

    def __init__(self, w, title):
        self.w, self.title, self.dir = w, title, w.path(f"{GATES}/{title}")
        self.dir.mkdir()                # a title is held once in a world

    def runs(self):
        """How many test runs with this task's work have begun, by their outputs (docs/core/spec/merge.md, "Owns")."""
        outputs = self.w.path(world.STATE + "/mergeq").glob("*/runs/*.out")
        return sum(f"held: {self.title}" in p.read_text().splitlines() for p in outputs)

    def answer(self, code):
        """The tests end with this exit code, now and whenever the batch is tested again."""
        new = self.dir / "answer.new"
        new.write_text(str(code))
        new.rename(self.dir / "answer")             # whoever sees the file sees all of it


def merging(w, title):
    """A finished task whose batch is at its tests -> (its id, its `Gate`)."""
    t, _ = w.new(title, "--worktree", "yes", env={"FAKE_BEACON_FILE": title + ".txt"})
    w.working(t)
    w.let_go(t)
    w.ended(t)
    for sign in w.path(w.tasks()[t]["workdir"]).glob("*.go*"):
        sign.unlink()                                       # the next worker of the task waits again
    gate = Gate(w, title)
    w.cc("merge", "enqueue", t)
    until(gate.runs, f"the tests of {title}'s batch run")
    assert runner(w), "nobody holds the runner's lock while a batch is tested"     # else "no runner" below would say nothing
    return t, gate


def runner(w):
    """The live process that works on the merge queue, by its lock (docs/core/spec/merge.md, "Owns")."""
    return w.holders(world.STATE + "/mergeq/repo/runner.lock")


def over(w):
    """Nothing waits and nothing runs. A batch whose runner was lost has no runner either, and is not over."""
    said = w.cc("merge", "status").out
    return "0 queued; runner none" in said and "running batch" not in said


def landed(w, title):
    return title + ".txt" in w.sh("git ls-tree --name-only main", cwd=world.REPO).split()


def suite(w):
    """Puts the tests into the repository's main branch; the world needs CONFIG."""
    w.path(GATES).mkdir()
    w.write(world.REPO + "/suite.sh", SUITE)
    w.sh("git add .; git commit -qm suite; git push -q origin main", cwd=world.REPO)
