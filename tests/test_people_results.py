# -*- coding: utf-8 -*-
"""The result card (`people_card`) against the known records of `test_people_numbers`' run of two people: each figure is counted here without the page's code."""
import json
import os
import statistics

from ccbridge import askq, askq_file, config, logs, tasks
from test_people_numbers import FIELDS, close, cost, person, run  # noqa: F401  (a fixture)
from test_usage_person import w  # noqa: F401  (a fixture)


def test_the_result_card_agrees_with_the_records(run):
    ve, ana = person(run, "ve")["results"], person(run, "ana")["results"]
    assert [(r["repo"], r["goal"], r["title"], r["changes"]) for r in ana] == [("one", "G-1", "A goal", 6), ("two", "G-1", "A goal", 3)]
    assert set(ana[1]) == {"repo", "goal", "title", "changes"}                  # fewer than 5: the number of changes, no average
    price = []
    for n in range(7):
        usd = 0.0
        for tid in (f"t-ve-{n}", f"r-t-ve-{n}"):
            for f in os.listdir(run.runs / tid / "sessions"):
                for line in (run.runs / tid / "sessions" / f).read_text().splitlines():
                    e = json.loads(line)
                    if e["type"] == "assistant":
                        usd += cost(e["message"]["model"], [e["message"]["usage"][k] for k in FIELDS])
        price.append(usd)
    (r,) = ve
    assert (r["changes"], r["priced"], r["timed"], r["back"], r["asked"]) == (7, 7, 7, 3, 3)
    close(r["usd"], sum(price) / 7)
    close(r["seconds"], statistics.median(3600 * (n + 1) for n in range(7)))
    assert ana[0]["back"] == 1 and ana[0]["asked"] == 0
    close(ana[0]["seconds"], statistics.median(600 * (n + 2) for n in range(6)))


def test_a_change_without_a_price_or_a_start_is_left_out_and_said(run):
    d = run.runs / "t-ve-1" / "sessions"
    for f in os.listdir(d):
        (d / f).write_text((d / f).read_text().replace("claude-opus-5-6", "claude-unpriced-9"))
    os.remove(run.home / "jobs" / "j-t-ve-2" / "meta.json")
    (r,) = person(run, "ve")["results"]
    assert (r["changes"], r["priced"], r["timed"]) == (7, 6, 6)
    t = person(run, "ve")["tokens"]
    assert t["total"]["unpriced"] > 1234 and next(m for m in t["models"] if m["model"] == "claude-unpriced-9")["usd"] is None


def test_an_answered_question_in_both_records_counts_once(run):
    tasks.Task(config.tasks_dir() / "t-ve-0").log_decision("ask-ve", "t-ve-0", "a question", "why")
    assert person(run, "ve")["results"][0]["asked"] == 3                        # the queue has two of this task already


def asked(run, who="ve"):
    return person(run, who)["results"][0]["asked"]


def put(run, qid, task, state="answered", **e):
    (run.home / "askq" / f"{qid}.json").write_text(json.dumps(dict(e, id=qid, task=task, state=state)))


def test_a_question_for_somebody_else_is_no_step_of_the_administrator(run):
    ve, ana = asked(run), asked(run, "ana")
    put(run, "Q90", "t-ana-0", plan="p-ana", asked_by="ana:app:x")
    put(run, "Q91", "t-ana-1", asked_by="ana:app:x")
    tasks.Task(config.tasks_dir() / "t-ana-2").log_decision("ask-ve", "t-ana-2", "Ve decides: x", "a stop condition: only Ve decides (Q92)")
    assert asked(run, "ana") == ana and asked(run) == ve
    put(run, "Q93", "t-ve-1", plan="p-ve", asked_by="app:x")
    assert askq.person_of(askq.get("Q90")) == "ana" and asked(run) == ve + 1 and asked(run, "ana") == ana
    put(run, "Q94", "t-ana-0", plan="p-ve", asked_by="app:x")                   # about her task, for the administrator to answer
    assert asked(run, "ana") == ana + 1


def test_a_needs_ve_line_about_a_task_counts(run):
    before, one = asked(run), str(run.tmp / "one")
    logs.write("please look at this", repo=one, kind="needs-ve", by="t-ve-1/x")
    assert asked(run) == before + 1
    logs.write("please look at that", repo=one, kind="needs-ve", by="orchestrator", about="t-ve-1")
    assert asked(run) == before + 2
    logs.write("one task writes about another", repo=one, kind="needs-ve", by="t-ana-0/x", about="t-ve-1")
    logs.write("about nothing", repo=one, kind="needs-ve", by="orchestrator")
    assert asked(run) == before + 3 and asked(run, "ana") == 0
    from ccbridge import mapfacts                                                # the Overview's map reads the same lines
    assert mapfacts.map_counts(run.now - 3600, run.now + 60)


def test_a_withdrawn_question_does_not_count(run):
    before, t = asked(run), tasks.Task(config.tasks_dir() / "t-ve-1")

    def ask(q, n):
        t.log_decision("ask-ve", t.id, f"Ve decides: {q}", f"a stop condition: only Ve decides (Q{n})")

    def clear(text):
        t.log_decision("ask-ve", t.id, f"cleared: {text}", "withdrawn by hand, no answer of Ve")
    ask("x", 71)
    assert asked(run) == before + 1
    clear("x")
    assert asked(run) == before
    ask("this; or that", 72)
    ask("this", 73)
    ask("stays", 74)
    clear("asked in a dialog; this; or that; this")                              # several at once, one with the separator in it, one the book never had
    assert asked(run) == before + 1
    put(run, "Q74", t.id, askq_file.WITHDRAWN)                                   # `log --done` withdraws in the queue alone
    assert asked(run) == before
    put(run, "Q75", t.id, askq_file.WITHDRAWN)
    assert asked(run) == before
    ask("x", 76)                                                                 # asked again after it was withdrawn
    assert asked(run) == before + 1
