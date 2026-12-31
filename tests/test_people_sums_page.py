# -*- coding: utf-8 -*-
"""What the page and the result cards of a core make of the sums of each home (docs/design/STORE.md 3.2, "Sums"): the ones the board counts itself, to each what is
theirs to see, with their age; a program that starts anew doubles nothing."""
import json
import time

import pytest

from ccbridge import (boardpeople, corehome, orch_ident, people_card, people_doc, people_sums, people_tokens, store_door_switch, store_sums,
                      usage_people)
from people_sums_case import rows, use
from test_people_numbers import close, counted, run      # noqa: F401 - a fixture
from test_store_door import door            # noqa: F401 - a fixture
from test_store_door_rights import two      # noqa: F401 - a fixture
from test_usage_person import SECRET, w     # noqa: F401 - a fixture


# --- what a home counts, and what a core shows of it ------------------------------------------------------------------------
@pytest.fixture
def core(run, monkeypatch):             # noqa: F811
    """The run of two people of `test_people_numbers`, as a core with an account of its own shows it: `core(who, days)` -> that person's row, made from
    what their program counts and hands in, while the core itself reads no session."""
    def handed(who):
        with monkeypatch.context() as m:
            if who != "ve":                                 # the job without a task lies in the first person's home, not in this one's
                m.setattr(usage_people, "_bare_files", lambda *a: ())
            m.setattr(people_tokens, "gather", gather), m.setattr(people_card, "_price", price)
            doc = json.loads(json.dumps(people_sums.use(who, run.now)))
        store_sums.clean("use", doc, run.now)
        return doc
    real, gather, price = people_doc._people, people_tokens.gather, people_card._price
    docs = {who: handed(who) for who in ("ve", "ana")}
    monkeypatch.setattr(corehome, "is_core", lambda: True)
    monkeypatch.setattr(boardpeople, "own", lambda: orch_ident.UNKNOWN)
    monkeypatch.setattr(people_doc, "_people", lambda recs, home: real(recs, "ve"))
    monkeypatch.setattr(people_tokens, "gather", lambda *a: (people_tokens.Into(), *gather(*a)[1:]))
    monkeypatch.setattr(people_card, "_price", lambda root, runs: None)

    def show(who, days=7, age=0.0):
        monkeypatch.setattr(store_sums, "read", lambda kind, viewer=None: {p: {"at": run.now - age, "age": age, "doc": d} for p, d in docs.items()})
        return next(p for p in people_doc.build(str(run.runs), "ve", days, run.now)["people"] if p["id"] == who)
    show.docs, show.run, show.again = docs, run, handed
    return show


@pytest.mark.parametrize("days", (1, 7, 30))
@pytest.mark.parametrize("who", ("ve", "ana"))
def test_people_sums_agree_with_the_direct_count(core, who, days):
    p, want = core(who, days), counted(core.run, who, days)
    got = p["tokens"]
    have = {"all": got["total"], **{("repo", r["name"]): r for r in got["repos"]}, **{("model", r["model"]): r for r in got["models"]},
            **{("day", r["day"]): r for r in got["days"] if r["tokens"]}}
    assert p["notes"] == [] and set(have) == set(want) and want["all"][0] > 1000
    for k, (n, usd) in want.items():
        close(have[k]["tokens"], n)
        close(have[k]["usd"] or 0.0, usd)


def test_people_sums_are_the_page_of_one_account(run, request):              # noqa: F811
    """Tokens by kind and the whole result card, both ways on the same data; the second count of the same home changes nothing."""
    direct = {p["id"]: (p["tokens"], p["results"]) for p in people_doc.build(str(run.runs), "ve", 7, run.now)["people"]}
    core = request.getfixturevalue("core")
    assert direct["ve"][1][0]["usd"] and direct["ve"][1][0]["asked"] == 3
    for who, (tokens, results) in direct.items():
        told = core(who)
        assert len(results) == len(told["results"]) and results
        for a, b in zip(results, told["results"]):
            assert {**a, "usd": None} == {**b, "usd": None} and (a.get("usd") or 0) == pytest.approx(b.get("usd") or 0, abs=0.001)
        assert tokens["total"] == pytest.approx(told["tokens"]["total"], abs=0.001)
        assert core.again(who) == core.docs[who]


def test_people_sums_hold_no_text_no_path_and_no_session(core):
    for doc in core.docs.values():
        said = json.dumps(doc)
        assert SECRET not in said and str(core.run.home) not in said and "/" not in said and "jsonl" not in said and "sessions" not in said


def test_people_sums_the_page_says_how_old_they_are(core):
    assert core("ana", age=600)["notes"] == []
    assert core("ana", age=3 * 3600)["notes"] == ["Tokens, prices and results are 3 hours old: this person's own program has not reported since."]
    gone = core("ana", age=8 * 86400)
    assert gone["notes"] == [people_doc.CORE] and gone["tokens"]["total"]["tokens"] == 0


def test_people_sums_a_persons_word_counts_for_their_own_changes_alone(core):
    was = core("ve")["results"]
    core.docs["ana"]["changes"].update({tid: [9999.0, 99] for tid in core.docs["ve"]["changes"]})
    assert core.docs["ve"]["changes"] and core("ve")["results"] == was


# --- who sees what -----------------------------------------------------------------------------------------------------------
def test_people_sums_a_private_repository_is_not_shown_to_others(two):       # noqa: F811
    two.db.admin("INSERT INTO repos (key, path, name, person) VALUES ('aaa', '/x/a', 'closed', 'bo'), ('bbb', '/x/b', 'open', NULL)")
    d = use()
    r = d["rows"]["7"][0]
    d["rows"]["7"] = [[r[0], rid, name, *r[3:]] for rid, name in (("aaa", "closed"), ("bbb", "open"), ("ccc", "unknown"))]
    with two():
        store_sums.hand_in("use", d)

    def seen(who):
        with store_door_switch.core_thread():
            return [x[2] for x in store_sums.read("use", who)["bo"]["doc"]["rows"]["7"]]
    assert seen("ve") == ["open", "other"] and seen("bo") == ["closed", "open", "unknown"]


# --- the person's program -----------------------------------------------------------------------------------------------------
def test_people_sums_the_persons_program_counts_and_hands_in(two, monkeypatch, capsys):          # noqa: F811
    counts, real = [], people_sums.use
    monkeypatch.setattr(people_sums, "use", lambda *a: counts.append(a) or real(*a))
    monkeypatch.setattr(boardpeople, "several", lambda who: True)
    r = people_sums.Round()
    r.round()
    assert rows(two.db) == {} and not counts                                    # the core is off: nothing is counted
    monkeypatch.setattr(corehome, "is_person", lambda: True)
    t = time.time()
    r.round(t), r.round(t + 60)
    got = rows(two.db)
    assert len(counts) == 1 and set(got) == {("ve", "use"), ("ve", "now")}, capsys.readouterr().err
    people_sums.Round().round(t + 90)                                          # started anew
    assert len(counts) == 2 and set(rows(two.db)) == set(got) and capsys.readouterr().err == ""
    monkeypatch.setattr(boardpeople, "several", lambda who: False)
    people_sums.Round().round(t + 120)
    assert len(counts) == 2                                                    # one person alone: nothing
