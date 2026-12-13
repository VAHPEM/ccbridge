# -*- coding: utf-8 -*-
"""A message stores the sender's open plans at send time (`from_plans`, `orch_comm.append` via
`orch_owner.open_plans_of`); the Log tab's thread view names them (`from_plan`) even after the plan changed owner,
and falls back to the after-the-fact `logwho.plan_at` for an old message or a malformed key. A system notice stores
none; a failing lookup never fails the send. Hermetic: scratch CCBRIDGE_HOME (fixtures of test_log_orch_readable)."""
import json

from test_log_orch_api import msg, now_ts, store
from test_log_orch_readable import ago, home, mid, plan  # noqa: F401 - `home` is a fixture
from ccbridge import config, jobs, logread, logwho, names, orch_comm, orch_owner


def fresh():
    names._dossiers.clear()
    names._cache.update(key=None, ix=None)
    logwho.forget()


def stored():
    p = config.orch_dir() / "messages.jsonl"
    return {x["id"]: x for x in (json.loads(s) for s in p.read_text().splitlines() if s.strip())}


def thread(root):
    return {m["id"]: m for m in logread.query("orch", "all", thread=root)["thread"]["messages"]}


def adopt_record(t, me):
    """What `orch_adopt.adopt` writes on the plan (owner, owner_source, adopted, owner_prev)."""
    t = type(t)(t.dir)
    old = orch_owner.derived_owner(t)[0]
    rec = {"by": me, "from": old, "ts": jobs.now_iso(), "why": "the old owner is gone", "boot": None}
    t.update(owner=me, owner_source="adopt", adopted=rec, owner_prev=old)
    fresh()


def test_from_plans_stored_with_the_senders_open_plans_only(home):
    _h, repo = home
    mine = plan(repo, "Mine", "alpha/p1", ago(hours=2))
    mine2 = plan(repo, "Mine too", "alpha/p1", ago(hours=1))
    plan(repo, "Done", "alpha/p1", ago(days=2), finished=ago(days=1))
    plan(repo, "Theirs", "alpha/p2", ago(hours=2))
    fresh()
    m = orch_comm.append("alpha/p1", ["alpha/p2"], "hello")
    s = orch_comm.post(["alpha/p1"], "a heads-up")
    st = stored()
    assert st[m["id"]]["from_plans"] == sorted([mine.id, mine2.id]) == m["from_plans"]
    assert "from_plans" not in st[s["id"]]
    other = orch_comm.append("alpha/p3", ["alpha/p1"], "no plans here")
    assert stored()[other["id"]]["from_plans"] == []
    assert thread(other["id"])[other["id"]]["from_plan"] == ""


def test_from_plans_survives_a_double_adopt(home):
    """A creates the plan, B adopts it, C adopts it: `plan_at` (only the last adopt record) loses A's time; the
    stored `from_plans` keeps it. And an owner rewritten without any record loses B's time too."""
    _h, repo = home
    p = plan(repo, "Hand-overs", "alpha/p1", ago(hours=3))
    fresh()
    pn = names.ref(p.id)
    a = orch_comm.append("alpha/p1", ["alpha/p2"], "A while it owns the plan")
    adopt_record(p, "alpha/p2")
    b = orch_comm.append("alpha/p2", ["alpha/p1"], "B while it owns the plan", re=a["id"])
    assert stored()[b["id"]]["from_plans"] == [p.id] and stored()[a["id"]]["from_plans"] == [p.id]
    adopt_record(p, "alpha/p3")
    assert logwho.plan_at("alpha/p1", a["ts"], {}) == ""          # the gap this key closes
    ms = thread(a["id"])
    assert ms[a["id"]]["from_plan"] == pn and ms[b["id"]]["from_plan"] == pn
    t = type(p)(p.dir)
    t.update(owner="alpha/p9", adopted=None, owner_prev=None)        # an owner change with no record
    fresh()
    logorch_reset()
    assert logwho.plan_at("alpha/p2", b["ts"], {}) == ""
    assert thread(a["id"])[b["id"]]["from_plan"] == pn


def logorch_reset():
    from ccbridge import logorch
    logorch._threads.clear()
    logorch._index.clear()


def test_from_plans_absent_on_an_old_message_falls_back_to_plan_at(home):
    h, repo = home
    p = plan(repo, "Old style", "alpha/p1", ago(hours=2))
    fresh()
    store(h, [msg(1, frm="alpha/p1", ts=now_ts(60))])
    want = logwho.plan_at("alpha/p1", now_ts(60), {})
    assert want == names.ref(p.id)
    assert thread(mid(1))[mid(1)]["from_plan"] == want


def test_from_plans_lookup_raising_still_sends_without_the_key(home, monkeypatch):
    def boom(_ident, limit=20):
        raise RuntimeError("dossiers unreadable")
    monkeypatch.setattr(orch_owner, "open_plans_of", boom)
    m = orch_comm.append("alpha/p1", ["alpha/p2"], "sent anyway")
    assert "from_plans" not in m and "from_plans" not in stored()[m["id"]]
    assert stored()[m["id"]]["text"] == "sent anyway"


def test_from_plans_malformed_is_ignored(home):
    h, repo = home
    p = plan(repo, "Fallback", "alpha/p1", ago(hours=2))
    fresh()
    want = names.ref(p.id)
    bad = ["P1", {"a": 1}, [1, 2], ["x"] * 1000, ["../../etc/passwd"], ["a" * 65], [""], [None], "t1-x"]
    store(h, [msg(1, frm="alpha/p1", ts=now_ts(600), text="root")]
          + [msg(2 + i, frm="alpha/p1", re=mid(1), ts=now_ts(500 - i), from_plans=v) for i, v in enumerate(bad)])
    ms = thread(mid(1))
    assert len(ms) == 1 + len(bad)
    assert all(m["from_plan"] == want for m in ms.values())


def test_from_plans_names_known_plans_only_in_plan_at_order(home):
    h, repo = home
    ps = [plan(repo, f"Plan {i}", "alpha/p1", ago(hours=2)) for i in range(10)]
    fresh()
    ids = [ps[9].id, ps[1].id, "t1213-000000-unknown-plan"]
    store(h, [msg(1, frm="alpha/p2", ts=now_ts(60), from_plans=ids),
              msg(2, frm="alpha/p2", re=mid(1), ts=now_ts(30), from_plans=[])])
    ms = thread(mid(1))
    assert ms[mid(1)]["from_plan"] == f"{names.ref(ps[1].id)} + {names.ref(ps[9].id)}" == "P2 + P10"
    assert ms[mid(2)]["from_plan"] == ""
