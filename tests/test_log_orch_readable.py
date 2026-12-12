# -*- coding: utf-8 -*-
"""The Orchestrators page as a readable conversation view (P60 · T1), server side: only conversations an
orchestrator wrote in by default (`notices` lists the notice-only ones too), stable labels (`logwho.stable_label`:
a name never changes over time), the sender's plan at the time of sending apart (`from_plan`), a reply line only when
the parent is not the message directly above (`reply_to`), and raw task ids in shown text by short name (display
only). Hermetic: scratch CCBRIDGE_HOME, fake repo (a `.git` folder)."""
import datetime
import json

import pytest

from test_log_orch_api import msg, now_ts, store
from ccbridge import config, logorch, logread, logwho, names, names_store, orch_ident, tasks, weblogs


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.delenv(orch_ident.ENV, raising=False)
    for reset in (logorch._index.clear, logorch._threads.clear, logwho.forget, names._dossiers.clear,
                  names_store._roots.clear, orch_ident.forget):
        reset()
    names._cache.update(key=None, ix=None)
    monkeypatch.setattr(logwho, "who_table", lambda now=None: [])
    repo = tmp_path / "alpha"
    (repo / ".git").mkdir(parents=True)
    yield h, repo
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()


def mid(i):
    return f"m-20261210T000000-{i:06x}"


def plan(repo, title, owner, created, finished=None):
    """A numbered plan owned by `owner`, its task.json's created / finished set (plans write "+0700", no colon)."""
    t = tasks.new_task(title, repo=str(repo), mode="plan", owner=owner)
    names_store.allocate(t)
    p = config.tasks_dir() / t.id / "task.json"
    d = json.loads(p.read_text())
    d["created"] = created.strftime("%Y-%m-%dT%H:%M:%S%z")
    if finished is not None:
        d.update(status="done", finished=finished.strftime("%Y-%m-%dT%H:%M:%S%z"))
    p.write_text(json.dumps(d))
    return t


def ago(**kw):
    return datetime.datetime.now().astimezone().replace(microsecond=0) - datetime.timedelta(**kw)


# ---- A: real conversations by default ------------------------------------------------------------------------
def test_readable_notices_hidden_by_default_and_listed_on_ask(home):
    h, _repo = home
    store(h, [msg(1, frm="ccbridge", kind="system", text="heads-up: a and b both change x.py", ts=now_ts(90)),
              msg(2, frm="ccbridge", kind="system", text="heads-up: c", ts=now_ts(80)),
              msg(3, frm="alpha/p1", re=mid(2), text="I merge first.", ts=now_ts(70)),
              msg(4, frm="ccbridge", kind="system", re=mid(3), text="reminder", ts=now_ts(65)),
              msg(5, frm="app:foo", to=["alpha/p2"], text="Can you wait?", ts=now_ts(60))])
    p = logread.query("orch", "all")
    assert [r["id"] for r in p["lines"]] == [mid(5), mid(2)] and (p["total"], p["pages"]) == (2, 1)
    full = logread.query("orch", "all", notices=True)
    assert [r["id"] for r in full["lines"]] == [mid(5), mid(2), mid(1)] and full["total"] == 3
    assert logread.query("orch", "all", thread=mid(1))["thread"]["count"] == 1     # ?thread= opens it either way
    assert [r["id"] for r in logread.query("orch", "all", q="x.py")["lines"]] == []
    assert [r["id"] for r in logread.query("orch", "all", q="x.py", notices=True)["lines"]] == [mid(1)]
    assert weblogs.PARAMS["notices"] == 1
    assert p["lines"][1]["preview"]["text"] == "I merge first."            # newest orchestrator-written, not the notice


def test_readable_notices_pages_count_the_filtered_list(home):
    h, _repo = home
    lines = [msg(i, frm="ccbridge", kind="system", ts=now_ts(1000 - i)) for i in range(60)]
    lines += [msg(100 + i, ts=now_ts(500 - i)) for i in range(3)]
    store(h, lines)
    p = logread.query("orch", "all")
    assert (p["total"], p["pages"], len(p["lines"])) == (3, 1, 3)
    full = logread.query("orch", "all", notices=True)
    assert (full["total"], full["pages"]) == (63, 2)


# ---- B: stable labels, the plan at the time, reply lines ----------------------------------------------------------
def test_readable_stable_labels():
    lb = logwho.stable_label
    assert lb("ccbridge/p1") == "ccbridge · pane 1" and lb("my/repo/p12") == "my/repo · pane 12"
    assert lb("ccbridge/eureka") == "Eureka · ccbridge" and lb("app:foo") == "app chat · foo"
    assert lb("repo:gamma") == "everyone on gamma" and lb("ccbridge", system=True) == "System"
    assert lb("ccbridge") == "ccbridge" and lb("all") == "all" and lb(None) == ""


def test_readable_overview_sender_label():
    from ccbridge import overview_relay
    assert logwho.stable_label(overview_relay.FROM) == "Overview pane" == logwho.stable_label(orch_ident.OVERVIEW)


def test_readable_labels_never_follow_a_later_plan(home):
    h, repo = home
    plan(repo, "Running marker", "alpha/p1", created=ago(hours=1))         # owned now, made after the message
    store(h, [msg(1, frm="alpha/p1", to=["beta/p2"], ts=now_ts(86400))])
    (row,) = logread.query("orch", "all")["lines"]
    m = logread.query("orch", "all", thread=mid(1))["thread"]["messages"][0]
    assert (m["from_label"], m["to_labels"], row["participants"]) == ("alpha · pane 1", ["beta · pane 2"],
                                                                      ["alpha · pane 1", "beta · pane 2"])
    assert "Running marker" not in json.dumps(row) + json.dumps(m)


def test_readable_plan_at_time_never_a_later_plan(home):
    h, repo = home
    earlier = plan(repo, "earlier", "alpha/p1", created=ago(days=3), finished=ago(days=1))
    later = plan(repo, "later", "alpha/p1", created=ago(hours=1))
    pe, pl = names.ref(earlier.id), names.ref(later.id)
    assert (pe, pl) == ("P1", "P2")
    store(h, [msg(1, frm="alpha/p1", ts=now_ts(4 * 86400), text="before any plan"),
              msg(2, frm="alpha/p1", re=mid(1), ts=now_ts(2 * 86400), text="during the earlier"),
              msg(3, frm="alpha/p1", re=mid(2), ts=now_ts(3 * 3600), text="between the two"),
              msg(4, frm="alpha/p1", re=mid(3), ts=now_ts(60), text="during the later"),
              msg(5, frm="ccbridge", kind="system", re=mid(4), ts=now_ts(30), text="notice")])
    ms = logread.query("orch", "all", thread=mid(1))["thread"]["messages"]
    assert [m["from_plan"] for m in ms] == ["", pe, "", pl, ""]
    both = plan(repo, "both", "alpha/p1", created=ago(seconds=20))   # after message 4
    logorch._threads.clear()
    ms = logread.query("orch", "all", thread=mid(1))["thread"]["messages"]
    assert ms[3]["from_plan"] == pl and logwho.plan_at("alpha/p1", now_ts(), {}) == f"{pl} + {names.ref(both.id)}"
    assert logwho.plan_at("alpha/p9", now_ts(), {}) == "" and logwho.plan_at("alpha/p1", "garbage", {}) == ""


def test_readable_plan_at_time_after_an_adopt(home):
    """An adopted plan: its old owner held it from created to the adopt, the adopter only after (orch_adopt's fields)."""
    h, repo = home
    t = plan(repo, "shared", "alpha/p1", created=ago(days=3))
    p = config.tasks_dir() / t.id / "task.json"
    d = json.loads(p.read_text())
    d.update(owner="alpha/p2", owner_source="adopt", owner_prev="alpha/p1",
             adopted={"by": "alpha/p2", "from": "alpha/p1", "ts": ago(days=1).strftime("%Y-%m-%dT%H:%M:%S%z"),
                      "why": "orphaned", "boot": 0})
    p.write_text(json.dumps(d))
    pn = names.ref(t.id)
    store(h, [msg(1, frm="alpha/p1", ts=now_ts(2 * 86400), text="p1 holds it"),
              msg(2, frm="alpha/p2", re=mid(1), ts=now_ts(2 * 86400 - 300), text="p2 before the adopt"),
              msg(3, frm="alpha/p1", re=mid(2), ts=now_ts(3600), text="p1 after the adopt"),
              msg(4, frm="alpha/p2", re=mid(3), ts=now_ts(60), text="p2 after the adopt")])
    ms = logread.query("orch", "all", thread=mid(1))["thread"]["messages"]
    assert [m["from_plan"] for m in ms] == [pn, "", "", pn]


def test_readable_reply_to_only_when_not_directly_above(home):
    h, _repo = home
    store(h, [msg(1, frm="ccbridge", to=["alpha/p1"], kind="system", text="heads-up", ts=now_ts(50)),
              msg(2, frm="alpha/p1", to=["beta/p2"], re=mid(1), ts=now_ts(40)),
              msg(3, frm="beta/p2", to=["alpha/p1"], re=mid(2), ts=now_ts(30)),
              msg(4, frm="app:foo", to=["alpha/p1"], re=mid(1), ts=now_ts(20)),
              msg(5, frm="alpha/p1", to=["app:foo"], re=mid(99), ts=now_ts(10))])
    ms = logread.query("orch", "all", thread=mid(1))["thread"]["messages"]
    assert [(m["from_label"], m["reply_to"]) for m in ms] == [
        ("System", ""), ("alpha · pane 1", ""), ("beta · pane 2", ""), ("app chat · foo", "System")]
    assert not any(k in m for m in ms for k in ("from_name", "to_names", "re_from"))
    (row,) = [r for r in logread.query("orch", "all")["lines"] if r["id"] == mid(1)]
    assert row["preview"]["from_label"] == "app chat · foo" and row["preview"]["reply_to"] == "System"
    assert row["participants"] == ["alpha · pane 1", "beta · pane 2", "app chat · foo"]      # "System" left out


# ---- E: raw task ids shown by short name ---------------------------------------------------------------------
def test_readable_short_name_for_known_task_ids(home):
    h, repo = home
    p = plan(repo, "readable log", "alpha/p1", created=ago(days=1))
    t = tasks.new_task("a step", repo=str(repo), plan=p.id)
    names_store.allocate(t)
    unknown = "t1211-001352-g-13-w1-t2-eureka-pane-i"
    path = store(h, [msg(1, text=f"{t.id} and {unknown} both change x.py; see {p.id}.", subject=f"about {t.id}")])
    before = path.read_bytes()
    m = logread.query("orch", "all", thread=mid(1))["thread"]["messages"][0]
    assert m["text"] == f"P1 · T1 and {unknown} both change x.py; see P1."
    (row,) = logread.query("orch", "all")["lines"]
    assert row["subject"] == "about P1 · T1" and row["preview"]["text"].startswith("P1 · T1 and ")
    assert path.read_bytes() == before                                     # display only
    assert logwho.short_ids("no ids here", {}) == "no ids here" and logwho.short_ids(None, {}) is None


def test_readable_waiting_stable_label(home):
    h, repo = home
    plan(repo, "Owned plan title", "alpha/p1", created=ago(hours=1))      # orch_display would give this title
    store(h, [msg(1, frm="beta/p2", to=["alpha/p1"], needs_reply=["alpha/p1"], ts=now_ts(60))])
    (row,) = logread.query("orch", "all")["lines"]
    assert row["waiting"] == ["alpha · pane 1"]
    assert "Owned plan title" not in json.dumps(row)
