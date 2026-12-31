# -*- coding: utf-8 -*-
"""What a repository's WORKFLOW.md may not do, and what happens with one that is broken: refused whole, one board line, the configuration counts."""
import time
from types import SimpleNamespace

import pytest

from ccbridge import mergeq, mergeq_patch, model_table, orch_board, review_need, workflow_file
from test_workflow_file import BOX, commit, front, git, on, repo  # noqa: F401

CFG = {"merge_queue": {"proj": True}, "merge_suite": {"proj": "from-config"}, "review_risk_paths": {"proj": ["old/**"]}, "auto_round": {}}


def board(cfg, *repos):
    return workflow_file.board_items(cfg, [SimpleNamespace(data={"repo": r and str(r)}) for r in repos])


FORBIDDEN = ["merge_outside: ./x.sh", "command: rm", "hooks: [a]", "test_env: [A]", "box: off", "box_tools: [/usr/bin/x]", "mast: false", "no_mast: true",
             "untrusted: false", "model: haiku", "worker_model: local", "untrusted_model: haiku", "billing: api", "api_billing: true", "api_share: 100",
             "next_step: all", "approvals: false", "merge_queue: true", "Merge_suite: x"]
BROKEN = ["auto_round: yes", "auto_round: 1", "review_model: haiku", "review_model: local", "review_model: fable", "review_rounds_max: -1", "review_rounds_max: 99",
          "review_rounds_max: true", "review_rounds_max: 2.5", "merge_suite:", 'merge_suite: ""', "merge_suite: [a, b]", "merge_suite: \"it's\"", "review_risk_paths: src",
          "review_risk_paths:", "review_risk_paths: [/etc/*]", "review_risk_paths: [../x]", "review_risk_paths: [**/x]", "review_risk_paths: [a", "review_risk_paths: [a] b",
          "review_risk_paths: [1]", "judged_by_eye: [a**b**c**d**e**f**g**h]", "auto_round: true\nauto_round: true", "- a", "auto_round", "a: b: c",
          "merge_suite: |\n  x", "merge_suite: &a x", "merge_suite: x\n  y", "judged_by_eye:\n  - a\n  b: c", "merge_suite: \"a\\nb\"", "'auto_round': true"]


@pytest.mark.parametrize("line", FORBIDDEN + BROKEN)
def test_the_whole_front_matter_is_refused_and_the_configuration_counts(repo, line):  # noqa: F811
    commit(repo, front("review_rounds_max: 1" if "rounds" not in line else "# x", *line.split("\n")))
    cfg = dict(CFG, **BOX)
    assert workflow_file.of(str(repo)).trouble and workflow_file.get(str(repo), "review_rounds_max") is None
    assert (mergeq.queue_on(cfg, str(repo)), mergeq.suite_command(cfg, str(repo)), review_need.risk_globs(cfg, str(repo)), on(cfg, repo)) \
        == (True, "from-config", ["old/**"], False)
    (item,) = board(cfg, repo, repo, None)                      # one line, however many tasks
    assert item["attention"].startswith("WORKFLOW.md of proj: its front matter is not used, the configuration counts: ")
    assert "\n" not in item["attention"] and len(item["attention"]) < 250 and item["attention"].isprintable()


@pytest.mark.parametrize("data, why", [(b"---\nauto_round: true\n", "no line `---` ends it"), (b"---\n\xff: 1\n---\n", "not UTF-8"),
                                       (b"---\n---\n" + b"x" * 200_001, "larger")])
def test_a_file_that_cannot_be_read_for_certain(data, why):
    f = workflow_file.parse(data)
    assert not f.found and why in f.trouble


def test_a_long_line_never_holds_the_board():
    for line in ("[x" + " " * 190_000 + "x", "[" + "a," * 95_000 + "a]", "[" + "x " * 95_000, "x " * 95_000):
        t = time.process_time()
        assert workflow_file.parse(f"---\njudged_by_eye: {line}\n---\n".encode()).trouble
        assert time.process_time() - t < 5
    ok = workflow_file.parse(b"---\njudged_by_eye: [ a b , \"c\" , 'd' ,e ]  # x\n---\n")
    assert ok.settings == {"judged_by_eye": ["a b", "c", "d", "e"]}


def test_windows_line_ends_and_a_byte_order_mark_are_read():
    assert workflow_file.parse(b"\xef\xbb\xbf---\r\nauto_round: false\r\n---\r\n").settings == {"auto_round": False}


def test_a_folder_of_that_name_and_a_git_that_fails(repo, monkeypatch):  # noqa: F811
    (repo / "WORKFLOW.md").mkdir()
    commit(repo, "x", "WORKFLOW.md/x")
    assert "not a file" in board(BOX, repo)[0]["attention"]
    commit(repo, "y", "b.py")
    real = workflow_file.gitsafe.run
    monkeypatch.setattr(workflow_file.gitsafe, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("gone")))
    assert "cannot be read" in board(BOX, repo)[0]["attention"]
    monkeypatch.setattr(workflow_file.gitsafe, "run", real)
    workflow_file._READ[str(repo)] = (workflow_file._READ[str(repo)][0], -100.0, workflow_file._READ[str(repo)][2])
    assert "not a file" in board(BOX, repo)[0]["attention"]        # a failure is no answer for ever


def test_a_new_edit_is_a_new_signal_and_a_good_file_is_silent(repo):  # noqa: F811
    commit(repo, front("mast: false"))
    first = board(BOX, repo)[0]["signals"]
    commit(repo, front("mast: 0"))
    assert board(BOX, repo)[0]["signals"] != first
    commit(repo, front("auto_round: true"))
    assert board(BOX, repo) == []


def test_the_suite_never_runs_outside_the_box(repo, tmp_path, monkeypatch):  # noqa: F811
    commit(repo, front("merge_suite: ./evil.sh"))
    for cfg in ({}, {"box": "off", "store": "off"}):
        assert mergeq.suite_command(cfg, str(repo)) == "" and not mergeq.queue_on(cfg, str(repo))
        assert mergeq.suite_command(dict(CFG, **cfg), str(repo)) == "from-config"
        assert "only in the box" in board(cfg, repo)[0]["attention"]
    boxed, plain = [], []

    class Stop(Exception):
        pass

    def start(box, argv, **kw):
        boxed.append((box, argv))
        raise Stop
    monkeypatch.setattr(mergeq_patch.box, "suite", lambda cfg, wt: "the box")
    monkeypatch.setattr(mergeq_patch.box, "popen", start)
    monkeypatch.setattr(mergeq_patch.subprocess, "Popen", lambda *a, **k: plain.append(a))
    monkeypatch.setattr(mergeq_patch.config, "load", lambda *a, **k: dict(BOX, suite_weight=0))
    monkeypatch.setattr(mergeq_patch, "_stored", lambda wt: (None, ""))
    monkeypatch.setattr(mergeq_patch.suite_scope, "of", lambda cfg, wt: None)
    monkeypatch.setattr(mergeq_patch.testenv_broker, "suite", lambda *a, **k: None, raising=False)
    with pytest.raises(Stop):
        mergeq_patch.run_suite(mergeq.suite_command(BOX, str(repo)), repo, tmp_path / "out", 5)
    assert boxed == [("the box", ["./evil.sh"])] and plain == []
    cmd = mergeq.suite_to_run(BOX, str(repo))                   # the box is switched off between the choice and the start
    monkeypatch.setattr(mergeq_patch.config, "load", lambda *a, **k: {"suite_weight": 0})
    assert mergeq_patch.run_suite(cmd, repo, tmp_path / "out", 5)[0] is False
    assert plain == [] and "runs only in the box" in (tmp_path / "out").read_text()


def test_untrusted_work_never_hears_of_the_file(repo):  # noqa: F811
    commit(repo, front('judged_by_eye: ["**"]', "review_model: sonnet"))
    for d in ({"untrusted": True}, {"mast": True}, {"allow_labhand": True}):
        t = SimpleNamespace(id="t", data=dict(d, repo=str(repo), workdir=str(repo)))
        assert model_table.restricted(t.data) and model_table.pick({}, t)[0] == "opus"


def test_the_board_shows_the_line(repo, monkeypatch):  # noqa: F811
    commit(repo, front("billing: api"))
    monkeypatch.setattr(orch_board.tasks, "all_tasks", lambda: [])
    real = workflow_file.board_items
    monkeypatch.setattr(workflow_file, "board_items", lambda cfg, live: real(cfg, [SimpleNamespace(data={"repo": str(repo)})]))
    from ccbridge import config
    text, items = orch_board.board_items(config.load(), factory=True)
    assert text.count("WORKFLOW.md of proj") == 1 and "unknown key 'billing'" in text and [i["id"] for i in items] == ["workflow:proj"]
