# -*- coding: utf-8 -*-
"""The pane's hook puts Ve's answers into a turn that begins, and after a compaction (`askq_hook`), whole, until they were taken. The hook
runs as Claude Code runs it: a process of its own. A pane is a folder."""
import json

from test_askq import ME, OTHER, w  # noqa: F401 - fixture

from ccbridge import askq, askq_file, askq_hook, termsess, webterm

def pane(w, n=1):  # noqa: F811
    """A pane's dir under its real name, which says whose it is."""
    d = termsess.pane_path(webterm.repo_key(w.repo), n)
    d.mkdir(parents=True, exist_ok=True)
    (d / "started.json").write_text(json.dumps({"pane": n, "repo": w.repo}))
    return d


PROMPT = {"hook_event_name": "UserPromptSubmit", "prompt": "go on"}


def answered(qid, words="Port 2, but only after the backup"):
    at = askq_file.path_of(askq.config.home(), qid)
    askq_file.write(at, dict(askq_file.read(at), state=askq.ANSWERED, words=words, answered_at="2026-12-27T10:00:00+0700", answered_by="ve", channel="app"))
    return qid


def told(w, event="prompt", payload=PROMPT, d=None, name="UserPromptSubmit"):  # noqa: F811
    got = w.hook(event, payload, d or pane(w))
    if got is None:
        return ""
    out = got["hookSpecificOutput"]
    assert out["hookEventName"] == name
    return out["additionalContext"]


def test_askq_answer_comes_with_the_next_prompt(w):  # noqa: F811
    p, _t = w.plan()
    qid = w.asked("Which port?", plan=p.id)
    assert told(w) == ""                                               # Ve has not answered
    answered(qid)
    for _ in range(2):                                                 # printed is not received
        got = told(w)
        assert "Which port?" in got and "but only after the backup" in got and f"`ccbridge ask take {qid}`" in got
        assert w.activity(pane(w))["state"] == "busy"
    assert told(w, d=pane(w, 2)) == ""                                  # another pane's
    p.update(owner=OTHER)
    assert told(w) == "" and qid in told(w, d=pane(w, 2))               # it goes with the plan
    w.be(OTHER)
    askq.take(qid)
    assert told(w, d=pane(w, 2)) == ""


def test_askq_answer_after_compaction_is_shown(w):  # noqa: F811
    qid = answered(w.asked())
    w.hook("prompt", PROMPT, pane(w))
    before = w.activity(pane(w))
    got = told(w, "start", {"hook_event_name": "SessionStart", "source": "compact"}, name="SessionStart")
    assert f"`ccbridge ask take {qid}`" in got and "but only after the backup" in got and w.activity(pane(w)) == before
    w.be(ME)
    askq.take(qid)
    assert told(w, "start", {"hook_event_name": "SessionStart", "source": "compact"}) == ""


def test_askq_prompt_names_an_answer_too_long_for_it(w):  # noqa: F811
    a, b = answered(w.asked("One?"), "x" * 7900), answered(w.asked("Two?"))
    got = told(w)
    assert "xxx" not in got and f"{a}: too long" in got and f"`ccbridge ask take {a}`" in got and "after the backup" in got and b in got
    assert len(got) < 10000


def test_askq_prompt_goes_on_when_ccbridge_cannot_be_asked(w, monkeypatch):  # noqa: F811
    qid = answered(w.asked())
    monkeypatch.setattr(askq_hook, "LIMIT_S", 0.0)
    got = askq_hook.told(str(pane(w)))
    assert qid in got and "ccbridge ask take" in got
    assert askq_hook.told(str(pane(w, 2))) == "" and askq_hook.told(str(w.home / "nowhere" / "x")) == ""
