# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 2.2; step 6c): what a job holds has an amount, a resource a capacity, and the claim gives a new job all of
what it wants or nothing. What is set up is in the config; a name that nobody set up has room for one job."""
import json
import os
import threading

import pytest
import store_both
import store_cluster                                                            # noqa: F401 - the suite's server
from ccbridge import config, holdroom, jobs, orch_tasks, resources, store, store_holds, tasks
from test_store_tasks_core import on                                            # noqa: F401 - a fixture

CARDS = {"card0": {"capacity": 24000, "unit": "MiB", "group": "card"}, "card1": {"capacity": 16000, "unit": "MiB", "group": "card"}}


def setup(have, **more):
    p = config.home() / "config.json"
    p.write_text(json.dumps(dict(json.loads(p.read_text()), resources=have, **more)))


def start(name, *holds, task=None):
    """A job that this process starts, as `ccbridge` does; `holds`: as after `--hold`."""
    got = resources.parse(holds)
    me = os.getpid()
    return jobs.new_job(name, "claude", cwd=f"/w/{name}", task=task, starter_pid=me, starter_start=jobs.proc_start(me), holds=list(got), **resources.given(got))


def held(db):
    return sorted(db.admin("SELECT resource, job_id, amount FROM holds"))


def table(db):
    return {r[0]: r[1:] for r in db.admin("SELECT name, capacity, unit, grp FROM resources")}


def end(j):
    j.end("done", {"status": "done"})


def test_store_holds_claim_two_share_a_card_and_the_third_waits(on):            # noqa: F811
    setup({"card0": CARDS["card0"]})
    a, b = start("a", "card0=10000"), start("b", "card0=14000")
    assert held(on) == [("card0", a.id, 10000), ("card0", b.id, 14000)] and jobs.holds_now(a) == ["card0"]
    with pytest.raises(resources.NotNow, match="waiting for card0") as e:
        start("c", "card0=1")
    assert e.value.names == ["card0"] and len(on.admin("SELECT 1 FROM jobs")) == 2      # nothing of it stays
    assert len(list(config.jobs_dir().iterdir())) == 2
    end(a)
    c = start("c", "card0=10000")
    assert held(on) == [("card0", b.id, 14000), ("card0", c.id, 10000)]


def test_store_holds_claim_any_card_takes_the_fullest_with_room(on):            # noqa: F811
    setup(CARDS)
    got = [start(n, f"card={a}").meta["held"] for n, a in (("a", 10000), ("b", 6000), ("c", 7000), ("d", 16000))]
    assert got == [{"card1": 10000}, {"card1": 6000}, {"card0": 7000}, {"card0": 16000}]
    with pytest.raises(resources.NotNow):
        start("e", "card=1001")
    assert start("f", "card=1000").meta["held"] == {"card0": 1000}


def test_store_holds_claim_a_group_without_a_number_is_the_whole_of_a_free_one(on):         # noqa: F811
    setup(CARDS)
    a = start("a", "card1=1")
    b = start("b", "card")
    assert held(on) == [("card0", b.id, 24000), ("card1", a.id, 1)] and resources.told(b.meta) == ["card0 (24000 MiB)"]
    with pytest.raises(resources.NotNow, match="waiting for card"):
        start("c", "card")
    end(a)
    assert start("c", "card").meta["held"] == {"card1": 16000}                  # the whole of the smaller one is a whole too
    assert on.admin("SELECT wants, amounts FROM jobs WHERE id = %s", (b.id,)) == [(["card0"], [24000])]


def test_store_holds_claim_without_a_number_shares_with_nobody(on):             # noqa: F811
    setup({"card0": CARDS["card0"]})
    a = start("a", "card0", "utm")
    assert held(on) == [("card0", a.id, 24000), ("utm", a.id, 1)] and table(on)["utm"] == (1, "piece", None)
    for want in ("card0=1", "card0", "utm", "utm=1"):
        with pytest.raises(resources.NotNow):
            start("b", want)


def test_store_holds_claim_all_or_nothing(on):                                  # noqa: F811
    setup({"card0": CARDS["card0"]})
    a = start("a", "docker")
    before = held(on)
    with pytest.raises(resources.NotNow, match="waiting for docker") as e:
        start("b", "card0=10", "docker", "kali")
    assert e.value.names == ["docker"] and held(on) == before == [("docker", a.id, 1)]


def test_store_holds_claim_twenty_at_once_never_pass_the_capacity(on):          # noqa: F811
    setup(CARDS)
    gate, most = threading.Barrier(20), []

    def one(i):
        gate.wait(30)
        try:
            return start(f"n{i}", "card=5000" if i % 2 else "card=7000").meta["held"]
        except resources.NotNow as e:
            most.append(str(e))
    got = [g for g in store_both.side_by_side(*[lambda i=i: one(i) for i in range(20)]) if g]
    sums = {n: sum(a for g in got for r, a in g.items() if r == n) for n in CARDS}
    assert all(sums[n] <= CARDS[n]["capacity"] for n in CARDS) and len(got) + len(most) == 20 and all("waiting for" in m for m in most)
    assert dict(on.admin("SELECT resource, sum(amount)::int FROM holds GROUP BY 1")) == {n: s for n, s in sums.items() if s}
    assert all(CARDS[n]["capacity"] - sums[n] < 7000 for n in CARDS)            # and none was sent away while there was room for it


def test_store_holds_claim_other_code_cannot_pass_the_capacity_either(on):      # noqa: F811
    setup({"card0": CARDS["card0"]})
    a, b = start("a", "card0=20000"), start("b", "docker")
    with pytest.raises(store.StoreError, match="no room for 5000 on card0") as e:
        with store.Writer("t").transaction() as tx:
            tx.run("INSERT INTO holds (resource, job_id, amount) VALUES ('card0', %(id)s, 5000)", {"id": b.id})
    assert isinstance(store_holds.not_now(e.value), resources.NotNow)
    assert held(on) == [("card0", a.id, 20000), ("docker", b.id, 1)]


def test_store_holds_claim_a_changed_capacity_waits_until_nobody_holds_it(on):  # noqa: F811
    setup({"card0": {"capacity": 100}})
    a = start("a", "card0")
    setup({"card0": {"capacity": 300}})                                         # raised under a job that holds the whole
    with pytest.raises(resources.NotNow):
        start("b", "card0=50")
    assert table(on)["card0"][0] == 100 and "0 of 100" in resources.report()
    end(a)
    assert "300 of 300" in resources.report()
    b, c = start("b", "card0=150"), start("c", "card0=150")
    assert table(on)["card0"][0] == 300
    setup({"card0": {"capacity": 200}})                                         # lowered under live holds
    start("d", "docker")
    assert table(on)["card0"][0] == 300
    end(b)
    with pytest.raises(resources.NotNow):
        start("e", "card0=200")
    end(c)
    assert start("e", "card0=200").meta["held"] == {"card0": 200} and table(on)["card0"][0] == 200


def test_store_holds_claim_a_name_that_left_the_config_is_one_piece_again(on):  # noqa: F811
    setup(CARDS)
    a = start("a", "card0=5")
    setup({})
    start("b", "docker")
    assert table(on)["card0"] == (24000, "MiB", "card") and table(on)["card1"] == (1, "piece", None)
    end(a)
    start("c", "kali")
    assert table(on)["card0"] == (1, "piece", None)


def test_store_holds_claim_a_name_that_becomes_a_group(on):                     # noqa: F811
    """`card` was a name of its own, with a row; once it names a group its old row is no card."""
    end(start("a", "card"))
    setup(CARDS)
    assert start("b", "card=1").meta["held"] == {"card1": 1}


def test_store_holds_claim_what_the_local_model_keeps_is_taken_off(on):         # noqa: F811
    """A fixed number of the config: a pause that unloads the model, or a model that was never loaded, leaves the capacity as it is."""
    setup({"card0": CARDS["card0"]}, support_model_keeps={"card0": 20000})
    with pytest.raises(resources.ResourceError, match="4001 of card0 is more than there is: 4000 MiB"):
        start("a", "card0=4001")
    assert start("a", "card0").meta["held"] == {"card0": 4000}


@pytest.mark.parametrize("more, says", [
    ({"support_model_keeps": {"card0": 24000}}, "support_model_keeps: 'card0'"), ({"support_model_keeps": {"nobody": 1}}, "support_model_keeps: 'nobody'"),
    ({"resources": {"card0": {"capacity": 0}}}, "resources: 'card0'"), ({"resources": {"card0": {"capacity": True}}}, "resources: 'card0'"),
    ({"resources": {"Card": {"capacity": 1}}}, "resources: 'Card'"), ({"resources": {"a": {"capacity": 1, "grp": "b"}}}, "resources: 'a'"),
    ({"resources": {"a": {"capacity": 1, "group": "a"}}}, "group"), ({"resources": {"utm": {"capacity": 1, "group": "lab"}}}, "utm belongs to no group"),
    ({"resources": []}, "must be objects")])
def test_store_holds_claim_a_wrong_config_is_refused_by_its_key(more, says):
    with pytest.raises(SystemExit) as e:
        config.validate(dict(config.DEFAULTS, **dict({"resources": {"card0": CARDS["card0"]}}, **more)))
    assert says in str(e.value)


def test_store_holds_claim_the_defaults_name_nothing_of_a_machine():
    assert config.DEFAULTS["resources"] == {} == config.DEFAULTS["support_model_keeps"]


def test_store_holds_claim_too_much_is_refused_in_one_sentence(on, tmp_path):   # noqa: F811
    setup(CARDS)
    for want, says in ((["card=24001"], "24001 of card is more than there is: 24000 MiB on one of them"), (["docker=2"], "2 of docker is more than there is: 1 piece"),
                       (["card=5", "card0"], "card means any of card0, card1: name card or card0, not both"), (["card0=1,card0=2"], "named twice"),
                       (["card0=0"], "a whole number > 0"), (["card0=x"], "a whole number > 0")):
        with pytest.raises(resources.ResourceError, match=says):
            resources.parse(want)
    t = tasks.new_task("big", repo=str(tmp_path))
    with pytest.raises(orch_tasks.OrchestratorError, match="more than there is"):
        orch_tasks.set_holds(t, ["card=30000"])
    assert "holds" not in t.data or not t.data["holds"]


def test_store_holds_claim_an_amount_above_a_capacity_that_shrank_starts_nothing(on):       # noqa: F811
    setup(CARDS)
    want = resources.parse(["card0=20000"])
    setup({"card0": {"capacity": 100}})
    with pytest.raises(store.StoreError, match="20000 of card0 is more than there is: 100 piece: no job was started"):
        jobs.new_job("a", "claude", cwd="/w/a", holds=list(want), **resources.given(want))
    assert on.admin("SELECT 1 FROM jobs") == [] and not list(config.jobs_dir().iterdir())


def test_store_holds_claim_with_the_store_off_an_amount_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "off"))
    with pytest.raises(resources.ResourceError, match="card=8000: an amount needs the store"):
        resources.parse(["card=8000"])
    assert resources.parse(["card,docker"]) == ["card", "docker"] and resources.given(resources.parse(["card"])) == {}


def test_store_holds_claim_room_for_an_older_one():
    have = holdroom.table({"resources": CARDS})
    room = holdroom.Room(have, [("card0", 20000), ("card1", 1000)])
    room.keep({"card": 16000})                                                  # fits nowhere: the one with most left is kept for it
    assert room.kept == {"card1": 16000} and room.fits("card", 4000) == "card0" and room.fits("card", 4001) is None
    room.keep({"card0": None})
    assert room.fits("card", 1) is None

    room = holdroom.Room(have, [("card0", 20000)])                              # 4000 and 16000 free: only card0 can ever hold it
    assert room.keep({"card": 22000}) and room.kept == {"card0": 22000} and room.fits("card", 4000) == "card1"
    room = holdroom.Room(have)
    assert not room.keep({"docker": None, "card": 24001}) and room.kept == {}   # never starts: nothing, also not of the rest


def test_store_holds_claim_room_for_an_older_one_while_a_change_waits():
    """`have`: as a held card counts still; `want`: as it will once it is free."""
    small, big = holdroom.table({"resources": {"card0": {"capacity": 100}}}), holdroom.table({"resources": {"card0": {"capacity": 200}}})
    room = holdroom.Room(small, [("card0", 10)], big)                           # raised: younger ones must not hold it for ever
    assert room.keep({"card0": 150}) and room.fits("card0", 1) is None
    room = holdroom.Room(big, [("card0", 10)], small)                           # lowered
    assert not room.keep({"card0": 150}) and room.kept == {}
