# -*- coding: utf-8 -*-
"""Short REQ titles (<= 60 characters): `req new --title`, the automatic follow-up title, `derive_title` for old REQs,
`names backfill`, `rename REQ-<n>`, `req list` / `req show`, API objects. Hermetic (the `env` fixture of
test_eureka_cli)."""
import json

import pytest

from ccbridge import eureka_store as store, orchestrator, req_titles, webeureka, webterm_eurekas
from ccbridge.req_titles import derive_title, req_label, req_title
from test_eureka_cli import _inconclusive, _task, env, run  # noqa: F401 - env is a fixture


def _new(env, capsys, *extra, q="Is new faster?"):
    t = _task(env)
    return run(capsys, "req", "new", "--repo", env.repo, "--kind", "experiment", "--question", q, "--decision", "d?",
               "--from-task", t, "--default", "keep", *extra)


def _old(env, q="Does the cache help? We measured it twice."):
    """An old REQ: filed, then its title key removed (what req.json looked like before titles)."""
    t = _task(env)
    doc, _c, _l = orchestrator.req_new({}, env.repo, "experiment", q, "d?", from_task=t, default="keep", title="x")
    store.update_req(doc["id"], lambda d: d.pop("title"))
    return doc["id"]


# --- new ------------------------------------------------------------------------------------------------------
def test_req_title_new_flag_required_and_nothing_filed(env, capsys):
    code, _out, err = _new(env, capsys)
    assert code == 2 and "60" in err and "--title" in err
    assert store.all_reqs() == []


@pytest.mark.parametrize("title,ok", [("a" * 60, True), ("a" * 61, False), ("   ", False), ("", False),
                                      ("  x  ", True)])
def test_req_title_new_limit_and_strip(env, capsys, title, ok):
    code, out, err = _new(env, capsys, "--title", title)
    assert (code == 0) == ok, err
    if ok:
        assert store.read_req(out.split()[0])["title"] == title.strip()
    else:
        assert "60" in err and store.all_reqs() == []


def test_req_title_new_stored(env, capsys):
    code, out, _ = _new(env, capsys, "--title", "Faster start?")
    assert code == 0 and store.read_req(out.split()[0])["title"] == "Faster start?"


def test_req_title_new_follow_up_automatic(env, capsys):
    rid, t = _inconclusive(env, capsys)
    doc, _c, _l = orchestrator.req_new({}, env.repo, "experiment", "Again?", "d?", from_task=t, default="keep",
                                       follow_up=rid)
    assert doc["title"] == f"Follow-up of {rid}: " + store.read_req(rid)["title"]
    store.update_req(rid, lambda d: d.update(title="w" * 60))
    doc2, _c, _l = orchestrator.req_new({}, env.repo, "experiment", "Again 2?", "d?", from_task=t, default="keep",
                                        follow_up=rid, approved_by="ve", words="ok")
    assert len(doc2["title"]) <= 60 and doc2["title"].startswith(f"Follow-up of {rid}: w") and doc2["title"].endswith("…")


def test_req_title_new_follow_up_cli_still_needs_title(env, capsys):
    rid, t = _inconclusive(env, capsys)
    code, _o, err = _new(env, capsys, "--follow-up", rid, q="x2")
    assert code == 2 and "--title" in err


# --- old ------------------------------------------------------------------------------------------------------
def test_req_title_old_derive_sentence_and_clause():
    assert derive_title("Does the cache help? We measured it twice.") == "Does the cache help"
    assert derive_title("Re-filing of REQ-22 (canceled 10 Dec 07:39 only because its run died)") == "Re-filing of REQ-22"
    assert derive_title("Why is it slow; and what else\nmore") == "Why is it slow"
    assert derive_title("Short. A much longer second sentence here") == "Short. A much longer second sentence here"


def test_req_title_old_derive_cut_and_edges():
    long = "word " * 30
    t = derive_title(long)
    assert len(t) <= 60 and t.endswith("…") and "  " not in t
    nb = derive_title("x" * 100)
    assert len(nb) == 60 and nb.endswith("…")
    assert derive_title("y" * 60) == "y" * 60
    assert derive_title("") == "untitled" and derive_title("  \n ") == "untitled"


def test_req_title_old_req_title_and_label():
    assert req_title({"id": "REQ-4", "title": " Mine ", "question": "q q q"}) == "Mine"
    assert req_title({"id": "REQ-4", "title": "  ", "question": "Is it really so? yes"}) == "Is it really so"
    assert req_label({"id": "REQ-43", "title": "T"}) == "REQ-43: T"


def test_req_title_old_backfill_only_missing_and_idempotent(env, capsys):
    a = _old(env)
    _c, out, _ = _new(env, capsys, "--title", "Keep me", q="other")
    b = out.split()[0]
    before_b = json.dumps(store.read_req(b), sort_keys=True)
    code, out, _ = run(capsys, "names", "backfill")
    assert code == 0 and a in out
    assert store.read_req(a)["title"] == "Does the cache help" and json.dumps(store.read_req(b), sort_keys=True) == before_b
    snap = json.dumps(store.read_req(a), sort_keys=True)
    out2 = run(capsys, "names", "backfill")[1]
    assert "REQ(s)" not in out2 and json.dumps(store.read_req(a), sort_keys=True) == snap


def test_req_title_old_reading_never_writes(env, capsys):
    a = _old(env)
    p = store.req_dir(a) / "req.json"
    raw = p.read_bytes()
    run(capsys, "req", "list"), run(capsys, "req", "show", a), run(capsys, "req", "show", a, "--json")
    run(capsys, "names", "backfill", "--dry-run")
    webeureka._req(a, store.read_req(a), {}, {})
    assert p.read_bytes() == raw and "title" not in store.read_req(a)


def test_req_title_old_rename_sets_and_validates(env, capsys):
    a = _old(env)
    assert run(capsys, "rename", a, "A new name")[0] == 0 and store.read_req(a)["title"] == "A new name"
    assert run(capsys, "rename", f"{__import__('os').path.basename(env.repo)}:{a}", "Via repo")[0] == 0
    assert store.read_req(a)["title"] == "Via repo"
    for bad in ("", "z" * 61):
        code, _o, err = run(capsys, "rename", a, bad)
        assert code != 0 and store.read_req(a)["title"] == "Via repo"
    assert run(capsys, "rename", "otherrepo:" + a, "x")[0] != 0
    assert run(capsys, "rename", "REQ-999", "x")[0] != 0


def test_req_title_old_non_string_question():
    assert req_title({"id": "REQ-1", "question": ["x"]}) == "untitled"
    assert req_title({"id": "REQ-1", "question": 5, "title": "  "}) == "untitled"


def test_req_title_old_surrogate_is_utf8_safe():
    t = req_title({"id": "REQ-1", "question": "bad \udce9 byte"})
    t.encode("utf-8")
    req_title({"id": "REQ-1", "title": "t\udce9"}).encode("utf-8")


def test_req_title_old_rename_bad_number_refused(env, capsys):
    for ref in ("REQ-0", "REQ-007"):
        code, _o, err = run(capsys, "rename", ref, "x")
        assert code == 2 and "not a REQ id" in err


# --- show -----------------------------------------------------------------------------------------------------
def test_req_title_show_list_and_show_lines(env, capsys):
    _c, out, _ = _new(env, capsys, "--title", "Faster start?")
    rid = out.split()[0]
    lst = run(capsys, "req", "list")[1]
    assert lst.startswith(f"{rid} submitted experiment repo \"Is new faster?\"") and f"{rid}: Faster start?" in lst
    shown = run(capsys, "req", "show", rid)[1]
    assert f"{rid}: Faster start?" in shown.splitlines() and "question: Is new faster?" in shown
    assert json.loads(run(capsys, "req", "show", rid, "--json")[1])["title"] == "Faster start?"
    assert json.loads(run(capsys, "req", "list", "--json")[1])[0]["title"] == "Faster start?"


def test_req_title_show_old_req_derived(env, capsys):
    a = _old(env)
    assert f"{a}: Does the cache help" in run(capsys, "req", "list")[1]
    assert json.loads(run(capsys, "req", "list", "--json")[1])[0]["title"] == "Does the cache help"


def test_req_title_show_api_objects_carry_title(env, capsys):
    a = _old(env)
    o = webeureka._req(a, store.read_req(a), {}, {})
    assert o["title"] == "Does the cache help"
    store.update_req(a, lambda d: d.update(title="Set"))
    assert webeureka._req(a, store.read_req(a), {}, {})["title"] == "Set"
    assert webterm_eurekas._req_row(store.read_req(a))["title"] == "Set"
