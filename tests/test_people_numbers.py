# -*- coding: utf-8 -*-
"""The People page's numbers against a count that uses none of its code (docs/design/APP-ONLY.md, "The People page"): a run of two people with known tokens,
prices, jobs, reviews and merges. The count here reads the files itself, with its own small price table; each figure agrees within 2 %."""
import collections
import datetime
import json
import os
import time

import pytest

from ccbridge import config, people_card, people_doc, people_machine, people_tokens, tasks
from test_usage_person import SECRET, w  # noqa: F401  (a fixture)

DAY = 86400
RATE = {"claude-opus-5-6": (4.0, 5.0, 0.20, 20.0), "claude-sonnet-5-6": (2.0, 2.5, 0.10, 10.0)}        # $ per million: input, cache write (5 min), cache read, output
FIELDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")


def iso(t):
    return datetime.datetime.fromtimestamp(t).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def close(a, b):
    assert a == pytest.approx(b, rel=0.02, abs=0.001), (a, b)


def message(mid, at, model, c):
    return {"type": "assistant", "timestamp": iso(at), "message": {"id": mid, "role": "assistant", "model": model, "usage": dict(zip(FIELDS, c)),
                                                                 "content": [{"type": "text", "text": SECRET}]}}


def cost(model, c):
    return sum(n * p for n, p in zip(c, RATE[model])) / 1e6


def session(w, tid, start, messages, result):  # noqa: F811
    """A session file of a task's run; `messages`: [(at, model, counters)]."""
    d = w.runs / tid / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    lines, by = [], collections.defaultdict(lambda: [0, 0, 0, 0])
    for n, (at, model, c) in enumerate(messages):
        lines.append(message(f"{tid}-{len(os.listdir(d))}-{n}", at, model, c))
        by[model] = [a + b for a, b in zip(by[model], c)]
    if result:
        mu = {m: dict(zip(("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens"), c), costUSD=cost(m, c)) for m, c in by.items()}
        lines.append({"type": "result", "subtype": "success", "usage": dict(zip(FIELDS, messages[-1][2])), "modelUsage": mu,
                      "total_cost_usd": sum(cost(m, c) for m, c in by.items())})
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(start)) + f"-{len(os.listdir(d)):05d}-001.jsonl"
    (d / name).write_text("".join(json.dumps(x) + "\n" for x in lines))


def change(w, n, who, repo, plan, took, back=None, **d):  # noqa: F811
    """A merged task of `who`, its job and its review; two models, spread over hours."""
    tid, end = f"t-{who}-{n}", w.now - (n % 6) * DAY - 5000
    w.task(tid, repo, status="done", merged="abc", worktree="/gone", finished=iso(end), owner="app:x" if who == "ve" else f"{who}:app:x", plan=plan, jobs=[f"j-{tid}"], **d)
    w.job(f"j-{tid}", repo, 0, kind="beacon", task=tid, created_ts=end - took - 50, started_ts=end - took, ended_ts=end, status="failed" if n == 3 else "done")
    session(w, tid, end - 4000, [(end - 4000 + 600 * k, "claude-opus-5-6" if k % 3 else "claude-sonnet-5-6", (100 + n, 2000 * k, 30000, 400 + k)) for k in range(6)], result=n % 2 == 0)
    rev = f"r-{tid}"
    w.task(rev, repo, status="done", review_of=tid, finished=iso(end), owner="app:x" if who == "ve" else f"{who}:app:x", plan=plan)
    session(w, rev, end - 900, [(end - 900, "claude-sonnet-5-6", (50, 1000, 9000, 700))], result=True)
    t = tasks.Task(config.tasks_dir() / tid)
    if back == "finding":
        p = w.home / "tasks" / tid / "task.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), reviews={rev: {"findings": {"F1": "S2", "F2": "skipped: small"}}})))
    elif back:
        t.log_decision(back, "P1", "more work", "why")
    return tid


@pytest.fixture
def run(w, monkeypatch):  # noqa: F811
    w.now = float(int(time.time()))
    monkeypatch.setattr(people_doc, "_machines", lambda *a: {})
    people_card._done.clear()
    w.config(prometheus_url="")
    a, b = w.repo("one"), w.repo("two")
    (w.home / "eureka" / "goals" / "G-1").mkdir(parents=True)
    (w.home / "eureka" / "goals" / "G-1" / "goal.json").write_text(json.dumps({"id": "G-1", "title": "A goal"}))
    for who in ("ve", "ana"):
        w.task(f"p-{who}", a, kind="plan", mode="plan", goal="G-1", owner="app:x" if who == "ve" else f"{who}:app:x", status="working")
    for n in range(7):
        change(w, n, "ve", a, "p-ve", 3600 * (n + 1), {1: "finding", 2: "reject", 4: "reopen"}.get(n))
        if n < 6:
            change(w, n, "ana", a, "p-ana", 600 * (n + 2), {5: "finding"}.get(n))
        if n < 3:
            change(w, n + 10, "ana", b, "p-ana", 100)
    # still at work; a commit of a job that is not merged counts nowhere; one from long ago
    w.task("t-open", a, status="working", owner="app:x")
    session(w, "t-open", w.now - 300, [(w.now - 300, "claude-opus-5-6", (9, 9, 9, 9)), (w.now - 20 * DAY, "claude-opus-5-6", (1, 1, 1, 1000000))], result=False)
    w.job("j-open", a, 0, kind="beacon", task="t-open", status="queued", ended_ts=None, created_ts=w.now - 60)
    w.job("bare", a, 1234, ago=3600)
    for tid in ("t-ve-0", "t-ve-0", "t-ve-5"):
        question(w, tid)
    return w


def question(w, tid):  # noqa: F811
    d = w.home / "askq"
    d.mkdir(exist_ok=True)
    n = len(list(d.glob("Q*.json"))) + 1
    (d / f"Q{n}.json").write_text(json.dumps({"id": f"Q{n}", "task": tid, "state": "answered"}))


def counted(w, who, days):  # noqa: F811
    """What the session files of `who`'s tasks say, straight from the lines: {"all" | ("repo", r) | ("model", m) | ("day", d): [tokens, usd]}."""
    out = collections.defaultdict(lambda: [0, 0.0])
    for tid in os.listdir(w.home / "tasks"):
        d = json.loads((w.home / "tasks" / tid / "task.json").read_text())
        if (d.get("owner") or "").startswith("ana:") != (who == "ana"):
            continue
        folder = w.runs / tid / "sessions"
        for f in os.listdir(folder):
            for line in (folder / f).read_text().splitlines():
                e = json.loads(line)
                at = e["type"] == "assistant" and datetime.datetime.fromisoformat(e["timestamp"][:-2] + ":" + e["timestamp"][-2:]).timestamp()
                if at and w.now - days * DAY < at <= w.now:
                    m = e["message"]
                    c = [m["usage"][k] for k in FIELDS]
                    for k in ("all", ("repo", os.path.basename(d["repo"])), ("model", m["model"]), ("day", time.strftime("%Y-%m-%d", time.localtime(at)))):
                        out[k][0] += sum(c)
                        out[k][1] += cost(m["model"], c)
    if who == "ve":                                                             # the job without a task: tokens without a model or a price
        for k in ("all", ("repo", "one"), ("model", "not recorded"), ("day", time.strftime("%Y-%m-%d", time.localtime(w.now - 3600)))):
            out[k][0] += 1234
    return out


def person(w, who, days=7):  # noqa: F811
    return next(p for p in people_doc.build(str(w.runs), "ve", days, w.now)["people"] if p["id"] == who)


@pytest.mark.parametrize("days", (1, 7, 30))
@pytest.mark.parametrize("who", ("ve", "ana"))
def test_tokens_and_list_price_by_repository_model_and_day(run, who, days):
    got, want = person(run, who, days)["tokens"], counted(run, who, days)
    rows = {"all": got["total"], **{("repo", r["name"]): r for r in got["repos"]}, **{("model", r["model"]): r for r in got["models"]},
            **{("day", r["day"]): r for r in got["days"] if r["tokens"]}}
    assert set(rows) == set(want) and want["all"][0] > 1000
    for k, (n, usd) in want.items():
        close(rows[k]["tokens"], n)
        close(rows[k]["usd"] or 0.0, usd)
    assert [r["name"] for r in got["repos"]] == sorted(r["name"] for r in got["repos"]) and [r["day"] for r in got["days"]] == sorted(r["day"] for r in got["days"])


def test_jobs_that_ran_wait_and_failed(run):
    for who in ("ve", "ana"):
        metas = [json.loads(p.read_text()) for p in (run.home / "jobs").glob("*/meta.json")]
        mine = [m for m in metas if ((m.get("task") or "").startswith("t-ana")) == (who == "ana")]
        ended = [m for m in mine if m["ended_ts"] and m["ended_ts"] > run.now - 7 * DAY]
        assert person(run, who)["jobs"] == {"ran": len(ended), "failed": sum(m["status"] == "failed" for m in ended), "running": 0,
                                            "waiting": sum(m["status"] == "queued" for m in mine)}


def test_no_text_of_a_session_and_no_path(run):
    text = json.dumps(people_doc.build(str(run.runs), "ve", 30, run.now))
    assert SECRET not in text and str(run.tmp) not in text


def test_the_split_adds_up_to_the_sessions_total(run):
    into, _, _ = people_tokens.gather(run.now, 30, "ve")
    for _, _, _, sessions in into.parts:
        for s in sessions:
            models = s.split.models()
            assert sum(sum(m.series.own) for m in models) == pytest.approx(sum(s.own), rel=0.001)
            if s.usd:
                assert sum(m.price for m in models) == pytest.approx(s.usd, rel=0.001)


def test_what_is_not_known_says_why_and_is_never_zero(run):
    got = people_machine.use("ana", None, DAY, config.load(), {}, people_machine.OFF, run.now)
    assert all(x["v"] is None and x["why"] for x in got.values()) and "Linux account" in got["cpu"]["why"] and "Prometheus" in got["home"]["why"]
