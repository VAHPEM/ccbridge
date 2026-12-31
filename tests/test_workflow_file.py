# -*- coding: utf-8 -*-
"""A repository's WORKFLOW.md (`workflow_file`): each key works from the committed file, the configuration is the fallback, and a
repository without the file behaves as before. What the file may not say: test_workflow_refused.py; reviews: test_workflow_reviews.py."""
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from ccbridge import approval_paths, config, merge_rule, mergeq, model_table, orch_auto, orch_trigger, review_need, tasks, workflow_file

ROOT = Path(__file__).resolve().parent.parent
BOX = {"box": "on"}


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(repo, text, name="WORKFLOW.md"):
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    r = tmp_path / "proj"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit(r, "x\n", "a.py")
    return r


def front(*lines):
    return "---\n" + "\n".join(lines) + "\n---\n# text: [not, yaml\n"


def on(cfg, repo):
    return orch_trigger.repo_on(cfg, SimpleNamespace(data={"repo": str(repo)}))


# --- each key ------------------------------------------------------------------------------------------------------------
def test_merge_suite_turns_the_queue_on(repo):
    assert not mergeq.queue_on(BOX, str(repo)) and mergeq.suite_command(BOX, str(repo)) == ""
    commit(repo, front('merge_suite: "tests/run.sh --"   # a note'))
    assert mergeq.queue_on(BOX, str(repo)) and mergeq.suite_command(BOX, str(repo)) == mergeq.suite_to_run(BOX, str(repo)) == "tests/run.sh --"


def test_merge_suite_keeps_this_machines_part_of_the_same_command(repo):
    commit(repo, front('merge_suite: "tests/run.sh --"'))
    for own, want in (("env PATH=/a:/b X=/c tests/run.sh --", "env PATH=/a:/b X=/c tests/run.sh --"), ("tests/run.sh --", "tests/run.sh --"),
                      ("env X=1 tests/old.sh --", "tests/run.sh --"), ("tests/run.sh", "tests/run.sh --"), ("'", "tests/run.sh --")):
        cfg = dict(BOX, merge_suite={"proj": own})
        assert mergeq.suite_command(cfg, str(repo)) == want and mergeq.queue_on(cfg, str(repo))
        assert isinstance(mergeq.suite_command(cfg, str(repo)), workflow_file.Boxed) == (own != want)


def test_auto_round_is_on_with_the_file_unless_it_says_no(repo):
    assert not on({}, repo)
    commit(repo, front("review_model: sonnet"))
    assert on({}, repo)
    commit(repo, front("auto_round: false"))
    assert not on({}, repo)


def test_auto_round_visits_a_repository_that_only_the_file_turns_on(repo, monkeypatch):
    seen = []
    ts = [SimpleNamespace(id="t1", data={"repo": str(repo)}, status=lambda: "review"),
          SimpleNamespace(id="t2", data={"repo": str(repo)}, status=lambda: "done")]
    monkeypatch.setattr(tasks, "all_tasks", lambda: ts)
    monkeypatch.setattr("ccbridge.orch_board.usage_waits", lambda cfg, *a: [])
    monkeypatch.setattr("ccbridge.orch_person.mine", lambda t: True)
    monkeypatch.setattr("ccbridge.stopall.stopped", lambda: False)
    monkeypatch.setattr(orch_auto, "_continue", lambda cfg, t, window: seen.append(t.id))
    orch_auto.auto_round({"auto_round": {}})
    assert seen == []
    commit(repo, front("auto_round: true"))
    orch_auto.auto_round({"auto_round": {}})
    assert seen == ["t1"]


@pytest.mark.parametrize("text", ['review_risk_paths: ["src/**", \'x/*.py\']', 'review_risk_paths:\n  - "src/**"\n  # note\n  - x/*.py   # why',
                                  'review_risk_paths:\n- "src/**"\n- x/*.py'])
def test_risk_paths_replace_those_of_the_configuration(repo, text):
    cfg = {"review_risk_paths": {"proj": ["old/**"]}}
    commit(repo, front(text))
    assert review_need.risk_globs(cfg, str(repo)) == ["src/**", "x/*.py"]
    assert merge_rule.risky(cfg, str(repo), ["src/a/b.py", "x/y.py", "old/z.py"]) == ["src/a/b.py", "x/y.py"]


def test_the_review_keys_and_their_defaults(repo):
    def got():
        return [workflow_file.get(str(repo), k) for k in ("review_model", "review_rounds_max", "judged_by_eye")]
    assert got() == [None, None, None]
    commit(repo, front())
    assert got() == ["sonnet", 3, []]
    commit(repo, front("review_model: opus", "review_rounds_max: 5", "judged_by_eye: [film/**]"))
    assert got() == ["opus", 5, ["film/**"]]


# --- the configuration is the fallback -------------------------------------------------------------------------------------
def test_a_key_the_file_leaves_out_comes_from_the_configuration(repo):
    cfg = dict(BOX, merge_queue={"proj": True}, merge_suite={"proj": "old"}, review_risk_paths={"proj": ["old/**"]})
    commit(repo, front("review_rounds_max: 2"))
    assert mergeq.queue_on(cfg, str(repo)) and mergeq.suite_command(cfg, str(repo)) == "old"
    assert review_need.risk_globs(cfg, str(repo)) == ["old/**"]


def test_a_false_in_the_configuration_stays_off(repo):
    commit(repo, front("merge_suite: x", "auto_round: true"))
    assert not mergeq.queue_on(dict(BOX, merge_queue={"proj": False}), str(repo))
    assert not on({"auto_round": {"proj": False}}, repo)


@pytest.mark.parametrize("text", [None, "# How we work\n\nauto_round: true\n", ""])
def test_without_a_front_matter_all_is_as_before(repo, text):
    if text is not None:
        commit(repo, text)
    f = workflow_file.of(str(repo))
    assert (f.found, f.trouble, workflow_file.stamp(str(repo))) == (False, "", "")
    for cfg, want in ((BOX, (False, "", [], False)), (
            dict(BOX, merge_queue={"proj": True}, merge_suite={"proj": "s"}, review_risk_paths={"proj": ["a/*"]}, auto_round={"proj": True}),
            (True, "s", ["a/*"], True))):
        assert (mergeq.queue_on(cfg, str(repo)), mergeq.suite_command(cfg, str(repo)), review_need.risk_globs(cfg, str(repo)), on(cfg, repo)) == want


def test_no_repository_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "WORKFLOW.md").write_text(front("auto_round: true"))
    assert [workflow_file.of(x) for x in (None, "", str(tmp_path / "gone"), str(tmp_path / "d"))] == [workflow_file.NONE] * 4


# --- which file ------------------------------------------------------------------------------------------------------------
def test_only_the_commit_counts_not_an_edit_nor_a_worktree(repo, tmp_path):
    commit(repo, front("review_risk_paths: [a/*]"))
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "task", str(wt))
    commit(wt, front("review_risk_paths: []"))                              # a worker's branch loosens its own review
    (repo / "WORKFLOW.md").write_text(front("review_risk_paths: []"))
    for p in (repo, wt):
        assert review_need.risk_globs({}, str(p)) == ["a/*"]
    git(repo, "checkout", "-q", "--", ".")
    git(repo, "merge", "-q", "--ff-only", "task")
    assert review_need.risk_globs({}, str(wt)) == []


def test_a_new_commit_is_seen_at_once_and_an_old_one_asks_git_once(repo, monkeypatch):
    calls, real = [], workflow_file._load
    monkeypatch.setattr(workflow_file, "_load", lambda *a: calls.append(a) or real(*a))
    for n in (1, 2):
        commit(repo, front(f"review_rounds_max: {n}"))
        assert [workflow_file.get(str(repo), "review_rounds_max") for _ in range(3)] == [n] * 3
    assert len(calls) == 2
    git(repo, "pack-refs", "--all")
    assert workflow_file._head(str(repo)) == git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "--detach")
    assert workflow_file._head(str(repo)) == git(repo, "rev-parse", "HEAD")


def test_a_change_of_the_file_is_reviewed_and_waits(repo):
    m = review_need.measure({}, str(repo), [(1, 0, "WORKFLOW.md")])
    assert (m["risk"], m["docs_only"]) == ("WORKFLOW.md", False) and review_need.meets({}, m)
    assert not review_need.meets({}, review_need.measure({}, str(repo), [(500, 0, "docs/WORKFLOW.md")]))
    assert merge_rule.risky({}, str(repo), ["WORKFLOW.md"]) and "WORKFLOW.md" in approval_paths.GUARDS


# --- ccbridge's own ----------------------------------------------------------------------------------------------------------
def test_ccbridges_own_file_is_its_configuration(repo):
    f = workflow_file.parse((ROOT / "WORKFLOW.md").read_bytes())
    assert (f.found, f.trouble) == (True, "")
    globs = f.settings.pop("review_risk_paths")
    assert f.settings == {"merge_suite": config.DEFAULTS["merge_suite"]["ccbridge"], "auto_round": True, "review_model": "sonnet",
                          "review_rounds_max": 0}
    # the list of the live configuration when the file was made: the default one and these, without jobunit.py
    more = [f"ccbridge/{x}.py" for x in ("box*", "apikey", "billing", "api_relay", "localmodel", "model_table")]
    assert globs == [g for g in config.DEFAULTS["review_risk_paths"]["ccbridge"] if g != "ccbridge/jobunit.py"] + more
    commit(repo, (ROOT / "WORKFLOW.md").read_text(encoding="utf-8"))
    d = {"repo": str(repo)}
    many = [SimpleNamespace(id=f"r{i}", status=lambda: "done") for i in range(9)]
    assert workflow_file.rounds_over(SimpleNamespace(data=d), many) == 0            # as before: no question after three rounds
    assert (workflow_file.get(str(repo), "review_rounds_max") or merge_rule.MAX_ROUNDS) == 3
    assert model_table.STRONG == ("opus", "fable")
