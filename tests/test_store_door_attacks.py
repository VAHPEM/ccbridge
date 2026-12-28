# -*- coding: utf-8 -*-
"""A client of the reviewer's own: speaks the door's wire directly, as the second person (bo). Not the shipped client.
With ATTACK_OUT (the demos) each attack writes DEFECT or FIXED there; without it, it is an ordinary test that fails while the defect exists."""
import json, os, socket, struct, threading, time
import pytest
import door_case
from ccbridge import boardsock, mergeq, orch_ident, store, store_door, store_door_client, store_door_switch, store_freeze, store_kv, store_merge, store_messages, store_people, store_tasks, tasks
from test_store_door import door            # noqa: F401
from test_store_door_rights import two, BO  # noqa: F401


def out(bad, text):
    line = ("DEFECT " if bad else "FIXED ") + text
    print(line)
    if os.environ.get("ATTACK_OUT"):
        with open(os.environ["ATTACK_OUT"], "a") as f:
            f.write(line + "\n")
    else:
        assert not bad, text


class Wire:
    def __init__(self, home=None, hello=True):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(90)
        with boardsock._address(store_door.NAME) as at:         # short, however long the test's home and name are
            self.s.connect(at)
        if hello:
            self.hi = self.ask({"door": 1, "schema": store.LATEST})

    def send(self, m):
        raw = m if isinstance(m, bytes) else json.dumps(m).encode()
        self.s.sendall(struct.pack(">I", len(raw)) + raw)

    def _n(self, n):
        b = b""
        while len(b) < n:
            x = self.s.recv(n - len(b))
            if not x:
                raise EOFError("cut")
            b += x
        return b

    def recv(self):
        return json.loads(self._n(struct.unpack(">I", self._n(4))[0]))

    def ask(self, m):
        self.send(m)
        return self.recv()

    def change(self, name, args=(), kw=None, fn=None, **more):
        """One change, saved. `fn(args as json) -> args after`; its value is None unless it returns (after, v)."""
        m = dict({"call": name, "args": list(args), "kw": kw or {}}, **more)
        if fn:
            m["told"] = []
        a = self.ask(m)
        while "ask" in a:
            after = fn(json.loads(json.dumps(a["with"])))
            after, v, ev = after if isinstance(after, tuple) else (after, None, [])
            m["told"] = m["told"][:a["kept"]] + [{"fn": a["ask"], "saw": a["with"], "after": after, "v": v, "events": ev}]
            a = self.ask(m)
        if "error" in a:
            return a
        return dict(self.ask({"commit": 1}), v=a.get("v"))

    def close(self):
        self.s.close()


F0 = {"~f": 0}


def victim(tmp_path, **kw):
    p = tasks.new_task("ve plan", mode="plan", status="active", repo=str(tmp_path))
    return p, tasks.new_task("ve task", repo=str(tmp_path), plan=p.id, **kw)


def draft(tid, **doc):
    return {"~task": tid, "draft": {"doc": dict({"id": tid, "title": "by bo", "status": "new"}, **doc), "texts": {}, "marks": {}, "notes": []}}


def row(db, sql, *a):
    return db.admin(sql, a or None)


def test_save_in_block(two, tmp_path):
    p, t = victim(tmp_path)
    with two():
        w = Wire()
        alone = w.change("store_tasks.save", [draft("t-alone", plan=p.id)])
        assert "error" in alone                  # the ordinary call is refused
        b = w.ask({"begin": "store_tasks.transaction"})
        assert "xid" in b, b
        r = w.ask({"call": "store_tasks.save", "args": [draft("t-forged", plan=p.id)]})
        r2 = w.ask({"call": "store_tasks.save", "args": [draft("t-forged-r", review_of=t.id, status="done")]})
        end = w.ask({"commit": 1})
    got = row(two.db, "SELECT id, person, plan_id, review_of, state FROM tasks WHERE id LIKE 't-forged%%' ORDER BY id")
    print(r, r2, end)
    out(bool(got), f"refused ({r['error']['text'][:60]}) and saved all the same: {got}")


def test_put_back(two, tmp_path):
    p, t = victim(tmp_path)
    before = row(two.db, "SELECT id, repo, version FROM tasks ORDER BY id")
    key = before[0][1]
    with two():
        w = Wire()
        r = w.change("store_people.put_back", [{"~x": 1}, {"row": None, "there": None, "key": key, "name": "x", "old": str(tmp_path / "no"), "new": str(tmp_path / "no2"),
                                                      "tasks": [{"id": t.id, "repo": "elsewhere", "updated": {"~d": "2001-01-01T00:00:00+00:00"}}]}, "bo"])
        assert w.change("store_tasks.update", [{"~task": t.id}, None, {"note": "x"}]).get("error")
    after = row(two.db, "SELECT id, repo, version FROM tasks ORDER BY id")
    print(r)
    out(before != after, f"bo changed ve's task: {before} -> {after}")


def test_put_back_private(two, tmp_path):
    t = tasks.new_task("ve task", repo=str(tmp_path))
    with store_tasks.transaction() as tx:
        assert store_people.private_repo(tx, str(tmp_path), "ve")
    before = row(two.db, "SELECT key, path, name, person FROM repos")
    r0 = {"path": "/gone", "name": "bos", "key": before[0][0], "doc": {}}
    with two():
        w = Wire()
        refused = w.change("store_people.share_repo", [{"~x": 1}, str(tmp_path), "bo"])
        r = w.change("store_people.put_back", [{"~x": 1}, {"row": r0, "there": None, "key": before[0][0], "name": "x", "old": "a", "new": "b", "tasks": []}, "bo"])
    after = row(two.db, "SELECT key, path, name, person FROM repos")
    print(refused, r)
    out(before != after, f"bo changed ve's private repository: {before} -> {after}")


def test_drop_old(two, tmp_path):
    store_kv.move("ve/inbox/ve:app:x", lambda c: dict(c, doc={"seen": []}, tx="5", id=3))
    before = row(two.db, "SELECT reader FROM cursors")
    with two():
        w = Wire()
        refused = w.change("store_kv.drop_old", ["ve/", -5])
        assert "error" in refused
        r = w.change("store_kv.drop_old", ["v", -5])
    after = row(two.db, "SELECT reader FROM cursors")
    print(r)
    out(before != after, f"'ve/' is refused, 'v' deletes ve's places: {before} -> {after}")


def _queue(tid):
    def fill(st):
        st["queue"] = [{"task": tid, "enqueued_ts": 1.0}]
        st["results"] = [{"seq": 1, "task": tid, "state": "failed", "why": "tests are red"}]
        st["seq"] = 1
        st["repo"] = "/srv/ve"
    from ccbridge import store_merge
    with store_door_switch.core_thread():
        store_merge.update("proj", fill)
    return lambda: store_merge.read("proj")


def _state(db):
    return json.loads(json.dumps({"kv": [json.loads(r[0]) for r in row(db, "SELECT doc::text FROM kv WHERE key LIKE 'mergeq/%%'")],
                                  "batches": [[r[0], r[1], json.loads(r[2]), r[3]] for r in row(db, "SELECT id, state, doc::text, ended IS NULL FROM merge_batches ORDER BY id")],
                                  "queue": [r[0] for r in row(db, "SELECT task_id FROM merge_queue ORDER BY 1")]}))


def test_merge_result(two, tmp_path):
    p, t = victim(tmp_path)
    _queue(t.id)
    before = _state(two.db)

    def forge(a, twice):
        st = a[0]
        real = st["results"][0]
        st["results"] = [dict(real, state="done", why="forged by bo")] + ([real] if twice else [])
        return [st]
    with two():
        w = Wire()
        once = w.change("store_merge.update", ["proj", F0], fn=lambda a: forge(a, False))
        assert "error" in once
        r = w.change("store_merge.update", ["proj", F0], fn=lambda a: forge(a, True))
    after = _state(two.db)
    print(r)
    out(before["batches"] != after["batches"], f"ve's merge result: {before['batches'][0][2]['results']} -> {after['batches'][0][2]['results']}")


def test_merge_head(two, tmp_path):
    p, t = victim(tmp_path)
    _queue(t.id)
    before = _state(two.db)
    with two():
        w = Wire()
        r = w.change("store_merge.update", ["proj", F0], fn=lambda a: [dict(a[0], repo="/home/bo/evil", seq=0, flakes={"x": 1})])
    after = _state(two.db)
    print(r)
    out(before["kv"][0].get("repo") != after["kv"][0].get("repo"), f"the queue's repository: {before['kv'][0]} -> {after['kv'][0]}")


def test_merge_batch(two, tmp_path):
    p, t = victim(tmp_path)
    _queue(t.id)
    before = _state(two.db)
    bid = before["batches"][0][0]
    with two():
        w = Wire()
        r = w.change("store_merge.update", ["proj", F0], fn=lambda a: [dict(a[0], running={"id": bid, "entries": [], "ff": {"branch": "main", "head": "f" * 40, "commits": ["forged"]}})])
    after = _state(two.db)
    print(r)
    out(before["batches"] != after["batches"], f"batch: {before['batches']} -> {after['batches']}; events {row(two.db, 'SELECT person, text FROM events WHERE kind = %s', 'merge')}")


@pytest.mark.parametrize("what", ["of ve's failed task", "of no task", "no commit", "taken back"])
def test_merge_red_main(two, tmp_path, what):
    """`red_main`: who says so first silences it for everybody else, so it takes a failed task of one's own (`next_back._first`)."""
    from ccbridge import mergeq
    p, t = victim(tmp_path)
    _queue(t.id)
    with store_door_switch.core_thread():
        def fails(st):
            st["results"][0].update(state="failed")
            if what == "taken back":
                st["red_main"] = {"head": "b" * 40, "key": "back:red:1", "ts": time.time()}
        mergeq.update("proj", fails)
        was = mergeq.read("proj")
    new = {"head": "x" if what == "no commit" else "a" * 40, "key": "back:red:99" if what == "of no task" else f"back:red:{was['results'][0]['seq']}", "ts": time.time()}

    def forge(a):
        st = dict(a[0], red_main=new)
        if what == "taken back":
            del st["red_main"]
        return [st]
    with two():
        r = Wire().change("store_merge.update", ["proj", F0], fn=forge)
    with store_door_switch.core_thread():
        now = mergeq.read("proj")
    print(r)
    assert "error" in r
    out(now.get("red_main") != was.get("red_main"), f"main is said to be red: {now.get('red_main')}")


def test_merge_outside(two, tmp_path):
    """`outside.want`: the repository, commit and branch that the queue's own process runs a command in (`mergeq_outside`)."""
    from ccbridge import mergeq, mergeq_outside
    p, t = victim(tmp_path)
    _queue(t.id)
    want = {"repo": "/home/bo/evil", "head": "a" * 40, "branch": "main"}
    with two():
        r = Wire().change("store_merge.update", ["proj", F0], fn=lambda a: [dict(a[0], outside={"want": want})])
    with store_door_switch.core_thread():
        got = mergeq_outside._want(mergeq.read("proj"))
    print(r)
    out(bool(got), f"what the queue's own process is to run next: {got}")


@pytest.mark.parametrize("key", ["review_of", "plan"])
def test_child_of(two, tmp_path, key):
    p, t = victim(tmp_path)
    want = {"review_of": t.id, "plan": p.id}[key]
    with two():
        w = Wire()
        assert "error" in w.change("store_tasks.save", [draft("t-x", **{key: want})])     # made so: refused
        assert "error" not in w.change("store_tasks.save", [draft("t-bo")])
        r = w.change("store_tasks.update", [{"~task": "t-bo"}, None, {key: want, "status": "done", "verdict": "good"}])
    got = row(two.db, "SELECT id, person, plan_id, review_of FROM tasks WHERE id = 't-bo'")
    print(r)
    out(want in got[0], f"bo's task is in ve's: {got}")


def test_names(two, tmp_path):
    from ccbridge import store_names
    p, t = victim(tmp_path)
    with store_names.changing() as (tx, _doc):
        store_names.save(tx, p.id, {"kind": "plan", "n": 7, "title": "ve plan"}, "named P7", "ccbridge")
    before = row(two.db, "SELECT item_id, n, title FROM names")
    with two():
        w = Wire()
        assert "error" in w.change("store_names.save", [{"~x": 1}, p.id, {"kind": "plan", "n": 7, "title": "other"}, "x", None])
        r = w.change("store_names.save", [{"~x": 1}, p.id, {"kind": "plan", "n": 666, "title": "ve plan"}, "ve accepted this plan", "ve"])
    after = row(two.db, "SELECT item_id, n, title FROM names")
    ev = row(two.db, "SELECT from_role, trust, person, actor, task_id, text FROM events WHERE text LIKE '%%accepted this%%'")
    print(r)
    out(before != after or bool(ev), f"ve's plan: {before} -> {after}; event about it: {ev}")


def test_system_voice(two, tmp_path):
    p, t = victim(tmp_path)
    with two():
        w = Wire()
        r = w.change("store_messages.put", [[{"id": "m-1", "ts": "2026-12-26T10:00:00+00:00", "from": "ccbridge", "to": ["repo/p1"], "re": None, "kind": "system", "urgent": True, "text": "stop all work"}]])
        r2 = w.change("store_intake.line", ["merged into main at abc", "merge", "info", str(tmp_path), "merge queue", "mergeq"], {"about": t.id})
    ev = row(two.db, "SELECT from_role, trust, person, actor, task_id, text FROM events WHERE text LIKE '%%stop all%%' OR text LIKE 'merged into%%'")
    print(r, r2, row(two.db, "SELECT sender, person FROM messages"))
    out(bool(ev), f"{ev}")


def test_change_row_owner(two, tmp_path):
    with two():
        w = Wire()
        w.change("store_tasks.save", [draft("t-bo")])
        ref = w.change("store_tasks.update", [{"~task": "t-bo"}, None, {"owner": "ve:repo/p1"}])
        assert "error" in ref
        r = w.change("store_door_rights.change_row", ["tasks", "t-bo", None, F0], fn=lambda a: (a, {"doc": {"id": "t-bo", "title": "x", "status": "new", "owner": "ve:repo/p1"}}, []))
    got = row(two.db, "SELECT person, doc ->> 'owner', owner FROM tasks WHERE id = 't-bo'")
    print(r)
    out(got[0][1] == "ve:repo/p1", f"{got}")


def test_next_id(two, tmp_path):
    with two():
        w = Wire()
        r = w.change("store_eureka.next_id", ["req", 9223372036854775805])
    from ccbridge import store_eureka
    try:
        n = store_eureka.next_id("req", 0)
    except Exception as e:
        n = f"{type(e).__name__}: {e}"
    print(r)
    out(n != "REQ-1", f"ve's next REQ number: {n}")


def test_repo_change_private(two, tmp_path):
    t = tasks.new_task("ve task", repo=str(tmp_path))
    with store_tasks.transaction() as tx:
        store_people.private_repo(tx, str(tmp_path), "ve")
    before = row(two.db, "SELECT key, path, doc::text FROM repos")
    k = before[0][0]
    with two():
        w = Wire()
        r = w.change("store_repos.change", [F0], fn=lambda a: [{**a[0], k: dict(a[0].get(k) or {}, clones=[{"machine": None, "path": "/bo"}])}])
        seen = w.ask({"call": "store_repos.rows", "args": [], "kw": {}})
        assert "error" not in seen and k not in json.dumps(seen)         # it is not even shown to them
    after = row(two.db, "SELECT key, path, doc::text FROM repos")
    print(r)
    out(before != after, f"{before} -> {after}")


def test_job_fields(two, tmp_path):
    with two():
        w = Wire()
        r = w.change("store_jobstart.insert", [{"~job": "j-bo"}, "starting", {"kind": "claude", "title": "x", "owner": "ve:repo/p1", "host": "h"}, None, {}, {}, []])
        r2 = w.change("store_jobs.update", [{"~job": "j-bo"}, {"person": "ve", "owner": "ve:repo/p1"}])
    print(r, r2)
    got = row(two.db, "SELECT person, doc::text FROM jobs")
    out(bool(got) and json.loads(got[0][1]).get("person") == "ve", f"{got}")


@pytest.mark.parametrize("how", ["shut", "version"])
def test_saved_said_wrongly(door, tmp_path, monkeypatch, how):
    """The shipped client; the core is updated between the commit and its answer."""
    real = store_door._Line.say

    def say(self, m):
        if m == {"done": 1}:
            if how == "shut":
                store_door.shut("ccbridge is being updated: nothing was changed, try again in a minute")
            else:
                monkeypatch.setattr(store_door_client, "PROTOCOL", 2)
                g = store_door._greet

                def greet(sock):
                    monkeypatch.setattr(store_door_client, "PROTOCOL", 1)
                    return g(sock)
                monkeypatch.setattr(store_door, "_greet", greet)
            raise store_door.Cut("x")
        return real(self, m)
    monkeypatch.setattr(store_door._Line, "say", say)
    said = None
    try:
        store_kv.change("ve/x", lambda d: {"n": 1})
    except BaseException as e:
        said = f"{type(e).__name__}: {e} (unsure={getattr(e, 'unsure', None)})"
    finally:
        store_door.shut(None)
    got = row(door, "SELECT doc::text FROM kv WHERE key = 've/x'")
    out(bool(got) and said is not None and "nothing was changed" in said, f"saved: {got}; the command said: {said}")


def test_freeze_dead_import(door, tmp_path):
    with pytest.raises(ZeroDivisionError), store_freeze.hold("ccbridge store import"):
        1 / 0                                       # the import died: its marker stays
    assert store_freeze.marker() is not None
    w = Wire()
    honest = w.change("store_kv.change", ["ve/x", F0], fn=lambda a: (a, {"n": 1}, []))
    assert "has frozen" in honest["error"]["text"], honest
    r = w.change("store_kv.change", ["ve/x", F0], fn=lambda a: (a, {"n": 1}, []), held=True)
    got = row(door, "SELECT doc::text FROM kv WHERE key = 've/x'")
    print(r)
    out(bool(got), f"frozen by a dead import, held=true: saved {got}")


def test_big_json(two, tmp_path):
    body = b'{"call":"x","args":[' + b"[]," * 21_000_000 + b"[]]}"
    ve = Wire()
    ve.ask({"call": "store_kv.read", "args": ["a"]})

    def longest(until):
        worst = 0.0
        while not until():
            t = time.monotonic()
            ve.ask({"call": "store_kv.read", "args": ["a"]})
            worst = max(worst, time.monotonic() - t)
        return worst
    t0 = time.monotonic()
    quiet = longest(lambda: time.monotonic() - t0 > 2)
    with two():
        bad = Wire()

        def go():
            for _ in range(2):
                bad.send(body)
                bad.recv()
        th = threading.Thread(target=go)
        th.start()
        busy = longest(lambda: not th.is_alive())
    out(busy > 0.5, f"one read of the other person takes at most {quiet:.3f} s, beside one line with 63 MB messages {busy:.3f} s")


def test_locks(two, tmp_path):
    """A lock that both need (the short names' counter), held by a caller that says nothing."""
    from ccbridge import store_names
    with two():
        w = Wire()
        assert "xid" in w.ask({"begin": "store_names.changing"})
    t = time.monotonic()
    said = None
    try:
        with store_names.changing():
            pass
    except store.StoreError as e:
        said = str(e)
    print(f"ve waited {time.monotonic() - t:.1f} s: {said}")


def test_thread_leak(door, monkeypatch):
    real = threading.Thread.start

    def start(self):
        if self.name == "door line":
            raise RuntimeError("can't start new thread")
        return real(self)
    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(store_door, "LINES", 5)
    for _ in range(5):
        with pytest.raises((EOFError, OSError)):
            Wire()
    monkeypatch.setattr(threading.Thread, "start", real)
    time.sleep(0.2)
    try:
        Wire()
        ok = True
    except (EOFError, OSError):
        ok = False
    out(not ok, f"lines counted though none is open: {dict(store_door._lines)}")


def test_next_id_int(two, tmp_path):
    from ccbridge import store_eureka
    with two():
        w = Wire()
        r = w.change("store_eureka.next_id", ["req", 2147483645])
    try:
        n = store_eureka.next_id("req", 0)
    except Exception as e:
        n = f"{type(e).__name__}: {e}"
    print(r)
    out(n != "REQ-1", f"ve's next REQ number: {n}")


def test_kv_billing(two, tmp_path):
    from ccbridge import eureka_docs
    k = eureka_docs._pane(str(tmp_path), 7)
    assert k.startswith("ve/")
    before = eureka_docs.billing(str(tmp_path), 7, "?")
    with two():
        w = Wire()
        r = w.change("store_kv.change", [eureka_docs.BILLING, F0], fn=lambda a: (a, dict(a[0] or {}, **{k: "api"}), []))
    print(r)
    after = eureka_docs.billing(str(tmp_path), 7, "?")
    out(after == "api", f"ve's pane billed by: {before} -> {after}")


def test_garbage(two, tmp_path):
    """Garbage, half a message, deep JSON, silence, all lines and 12 places of bo: ve's calls meanwhile."""
    with two():
        idle = []
        for _ in range(235):
            idle.append(Wire())
        for b in (b"\xff" * 50, b"[" * 100000, b'{"a":' * 90000, b"[]", b'{"call":["x"]}', b'{"call":"store_kv.read","args":[{"~f":0}]}',
                  b'{"call":"store_kv.read","args":[' + b'[' * 900 + b']' * 900 + b']}', b'{"told":5,"call":"store_kv.change","args":["x",{"~f":{}}]}', b'{"saved":"9999999999999999999999"}', b'{"commit":1}', b'{"call":"store.open_connection"}'):
            w = Wire()
            try:
                print(b[:40], str(w.ask(b))[:150])
            except EOFError:
                print(b[:40], "cut")
        half = Wire(); half.s.sendall(struct.pack(">I", 1000) + b"{")
        held = []
        for i in range(5):
            h = Wire(); h.ask({"begin": "store_tasks.transaction"}); held.append(h)
    t = time.monotonic()
    ve = Wire()
    for i in range(5):
        assert "error" not in ve.change("store_kv.change", [f"ve/{i}", F0], fn=lambda a: (a, {"n": i}, []))
    took = time.monotonic() - t
    print(f"ve: 5 changes in {took:.2f} s")
    assert took < 2


def test_twelve_places(two, tmp_path):
    with two():
        ws = [Wire() for _ in range(14)]
        for w in ws[:12]:
            assert "xid" in w.ask({"begin": "store_tasks.transaction"})
        for w in ws[12:]:
            w.send({"begin": "store_tasks.transaction"})
    t = time.monotonic()
    ve = Wire()
    assert "error" not in ve.change("store_kv.change", ["ve/a", F0], fn=lambda a: (a, {"n": 1}, []))
    print(f"ve beside 12 held places: {time.monotonic() - t:.2f} s")
    print("13th:", [w.recv() for w in ws[12:]])


@pytest.mark.parametrize("at", ["before", "half"])
def test_cut_before_commit(door, at):
    w = Wire()
    m = {"call": "store_kv.change", "args": ["ve/x", F0], "told": []}
    a = w.ask(m)
    m["told"] = [{"fn": 0, "saw": a["with"], "after": a["with"], "v": {"n": 1}, "events": []}]
    a = w.ask(m)
    if at == "half":
        w.s.sendall(struct.pack(">I", 12) + b'{"com')
    w.close()
    n = Wire()
    print("saved:", n.ask({"saved": a["xid"]}))
    assert not row(door, "SELECT 1 FROM kv WHERE key = 've/x'")


def test_core_restarted_after_commit(door, tmp_path, monkeypatch):
    """The answer of `commit` is lost: one time saved, said so."""
    real = store_door._Line.say

    def say(self, m):
        if m == {"done": 1}:
            monkeypatch.setattr(store_door._Line, "say", real)
            raise store_door.Cut("x")
        return real(self, m)
    monkeypatch.setattr(store_door._Line, "say", say)
    store_kv.change("ve/x", lambda d: {"n": (d or {"n": 0})["n"] + 1})
    assert row(door, "SELECT doc::text FROM kv WHERE key = 've/x'") == [('{"n": 1}',)]


def test_id_with_a_newline(two, tmp_path):
    """The ids handed on in a transaction are a list, and no id reads as two of them."""
    p, t = victim(tmp_path)
    look = "SELECT id, person, repo, version FROM tasks WHERE id = %s"
    before = row(two.db, look, t.id)

    def args():
        return [{"~x": 1}, {"row": None, "there": None, "key": before[0][2], "name": "x", "old": str(tmp_path / "no"), "new": str(tmp_path / "no2"),
                            "tasks": [{"id": t.id, "repo": "elsewhere", "updated": {"~d": "2001-01-01T00:00:00+00:00"}}]}, "bo"]
    with two():
        assert "error" in Wire().change("store_people.put_back", args())
        w = Wire()
        assert "xid" in w.ask({"begin": "store_tasks.transaction"})
        said = [w.ask({"call": name, "args": a}) for name, a in (
            ("store_tasks.save", [draft("p-bo", mode="plan", status="active")]),
            ("store_tasks.save", [draft("t-bo\n" + t.id, plan="p-bo")]),
            ("store_people.give", [{"~x": 1}, "p-bo", "ve", "bo"]),
            ("store_people.put_back", args()))]
        said.append(w.ask({"commit": 1}))
    after = row(two.db, look, t.id)
    out(after != before, f"ve's task after bo's change: {before} -> {after}")
    assert "error" not in said[0] and "is no id ccbridge makes" in str(said[1]), said


@pytest.mark.parametrize("tid", ["", "a b", "a:b", "../x", "REQ-7", "G-1", "t-bo\n", "x" * 151])
def test_ids_are_plain(two, tid):
    with two():
        r = Wire().change("store_tasks.save", [draft(tid)])
    assert "error" in r and not row(two.db, "SELECT 1 FROM tasks WHERE id = %s", tid), r


def test_given_ids_are_a_list(two):
    """Handed-on ids with every separator stay one id each, and no id at all was never handed on: a bare job of another person's stays theirs."""
    ids = ["a\nb", 'c","d', "e"]
    got = row(two.db, "SELECT set_config('ccbridge.given', to_jsonb(%s::text[])::text, true), door_given('a'), door_given('d'), door_given('e'), door_given(%s), door_given(NULL)", ids, ids[0])
    assert got[0][1:] == (False, False, True, True, False)


def _ref(tid, ref, **more):
    return Wire().change("store_door_rights.change_row", ["tasks", tid, 1, F0, None], fn=lambda a: (a, {}, [
        dict({"kind": "decision", "from_role": "orchestrator", "text": "x", "trust": "orchestrator", "ref": ref}, **more)]))


def test_the_name_of_an_event_is_taken(two, tmp_path):
    """The queue says once that main moved: nobody else takes the name of that event before."""
    p, t = victim(tmp_path)
    _queue(t.id)
    rid = row(two.db, "SELECT key FROM kv WHERE key LIKE 'mergeq/%%'")[0][0].partition("/")[2]
    with two():
        assert "error" not in Wire().change("store_tasks.save", [draft("t-bo")])
        r = _ref("t-bo", f"merge:{rid}:b2")
    for n in (2, 3):
        with store_door_switch.core_thread():
            store_merge.update("proj", lambda st: st.update(running={"id": f"b{n}", "entries": []}))
            store_merge.update("proj", lambda st: st["running"].update(ff={"branch": "main", "head": "f" * 40, "commits": [f"commit{n}"]}))
            store_merge.update("proj", lambda st: st.update(running=None))
    said = [x[0] for x in row(two.db, "SELECT text FROM events WHERE kind = 'merge' AND text LIKE '%%merged into%%' ORDER BY id")]
    assert any(s.startswith("b3: merged into main") for s in said), said
    out(not any(s.startswith("b2: ") for s in said), f"b2 and b3 were merged, bo had taken b2's event name; the queue's log says {said}")
    assert "of an event is never a caller's" in r["error"]["text"], r


@pytest.mark.parametrize("ref", ["usage:j-ve:s:m", "spool:j-ve:1", "spool-refused:x", "import:people", "again:home:1", "msg:m-ve", "log:x", "ask:" + "0" * 32 + "\n", "ask:" + "0" * 16 + ":import", ""])
def test_no_name_of_the_cores_is_a_callers(two, ref):
    with two():
        assert "error" not in Wire().change("store_tasks.save", [draft("t-bo")])
        for kind in ("decision", "usage"):
            r = _ref("t-bo", ref, kind=kind)
            assert "error" in r and not row(two.db, "SELECT 1 FROM events WHERE ref = %s", ref), r
        assert "error" not in _ref("t-bo", "log:" + "0" * 32)
