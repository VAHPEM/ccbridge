# -*- coding: utf-8 -*-
"""Finished tasks with files of the scenario's choice, and a repository whose tests are small shell files: for the scenarios of the part `merge`.
`merges.py` holds a batch at its tests; the tests here do so too, say which tree they ran on, and name each red test as pytest does."""
import merges
import world
from world import REPO, until

CONFIG = {"merge_queue": {"repo": True}, "merge_suite": {"repo": "/bin/sh suite.sh --all"}}
# `--all`, then nothing (every test) or the names of the tests to run alone. A test is a file tests/test_*.sh; one that is not in the tree is left out.
SUITE = merges.SUITE + """[ "$1" != --all ] || shift
[ $# -gt 0 ] || { export whole=yes; set -- tests/test_*.sh; }
red=0
for t in "$@"; do
  [ -e "${t%%::*}" ] || continue
  /bin/sh "${t%%::*}" || { echo "FAILED ${t%%::*}::test"; red=1; }
done
[ $red = 1 ] || [ -z "$whole" ] || echo "green: $(git rev-parse 'HEAD^{tree}')"
exit $red
"""


def suite(w, **files):
    """Puts the tests and these files ({path: text}) into main."""
    w.path(merges.GATES).mkdir()
    w.write(REPO + "/suite.sh", SUITE)
    main(w, "suite", **files)


def main(w, message, **files):
    """A commit of a person on main, in the checkout."""
    for name, text in files.items():
        w.write(f"{REPO}/{name}", text)
    w.sh(f"git add -A . && git commit -qm '{message}'", cwd=REPO)
    return rev(w)


def rev(w, what="main"):
    return w.sh(f"git rev-parse '{what}'", cwd=REPO).strip()


def ready(w, title, *options, **files):
    """A task whose worker has ended with TITLE.txt and these files ({path: text}) in its worktree -> its id."""
    t, _ = w.new(title, "--worktree", "yes", *options, env={"FAKE_BEACON_FILE": title + ".txt"})
    w.working(t)
    w.let_go(t)
    w.ended(t)
    for name, text in files.items():
        w.write(f"{folder(w, t)}/{name}", text)
    return t


def folder(w, t):
    return w.tasks()[t]["workdir"]


def told(w, t):
    """What `ccbridge merge status` says of the results of this task, oldest first."""
    return [ln.partition(f"{t}: ")[2] for ln in w.cc("merge", "status").out.splitlines() if f" {t}: merge_" in ln]


def over(w):
    until(lambda: merges.over(w), "the merge queue has nothing left")


def green(w):
    """The trees on which the whole suite has passed, by the outputs of the test runs."""
    outputs = w.path(world.STATE + "/mergeq").glob("*/runs/*.out")
    return {ln.split()[1] for p in outputs for ln in p.read_text().splitlines() if ln.startswith("green: ")}


def kill_runner(w):
    """Ends the merge worker at once -> was there one."""
    was = merges.runner(w)
    for p in was:
        w.cell.kill(p["pid"])
    until(lambda: not {p["pid"] for p in was} & {p["pid"] for p in w.cell.ps()}, "the merge worker is gone")
    return bool(was)
