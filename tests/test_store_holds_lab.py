# -*- coding: utf-8 -*-
"""The lab's rules for holds, in both settings (docs/design/STORE.md 2.2; step 6c). What a name stands for is `resources.reach`'s word alone, for files and
rows alike: the names of today collide with themselves only, and a rule that joins or shuts out names is kept by the claim too."""
import json

import pytest
import store_both
import test_lab_third_machine
import test_resources
from ccbridge import config, jobs, orch_base, resources
from test_store_holds_claim import held
from test_store_holds_start import begin, clean, task                           # noqa: F401 - `clean` is a fixture
from test_store_tasks_core import on                                            # noqa: F401 - a fixture

LAB = ("kali", "ubuntu-desktop", "utm", "windows-desktop")
ROWS = "rows"


@pytest.fixture(params=["files", ROWS])
def both(request, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    with store_both.setting(request.param, str(home)) as db:
        yield db


def names_held():
    """{resource: [task]}, by the function that everybody asks."""
    return {r: [tid for _, tid in js] for r, js in resources.holders().items()}


def run(t):
    """Start it up to its job's record: whether it got one."""
    job, why = begin(t)
    if job:
        t.add_job(job)
        t.update(status="active", queued_ts=None)
    return job


@pytest.mark.parametrize("a", LAB)
@pytest.mark.parametrize("b", LAB)
def test_store_holds_lab_a_name_collides_with_itself_only(both, tmp_path, a, b):
    first, second = task(tmp_path, "one", a), task(tmp_path, "two", b)
    assert run(first) and bool(run(second)) == (a != b)
    assert names_held() == ({a: [first.id]} if a == b else {a: [first.id], b: [second.id]})
    if a == b:
        assert second.status() == "queued" and f"waiting for {a} (held by {first.id}" in second.data["queued_reason"]
        first.last_job.end("done", {"status": "done"})
        assert run(second) and names_held() == {b: [second.id]}


def test_store_holds_lab_all_of_it_waits_for_each_and_keeps_its_place(both, tmp_path):
    one, all_, late = task(tmp_path, "one", "utm"), task(tmp_path, "all", *LAB), task(tmp_path, "late", "kali")
    assert run(one) and not run(all_) and all_.data["waiting_for"] == ["utm"]
    assert not run(late) and f"waiting for kali: {all_.id} queued earlier" in late.data["queued_reason"]       # the one that waits for more is not starved
    one.last_job.end("done", {"status": "done"})
    assert not run(late) and run(all_) and names_held() == {r: [all_.id] for r in (*LAB, resources.WHOLE)}


def shuts_out(holds):
    """A rule as the lab has it for a third machine: who holds both machines uses the net alone."""
    holds = list(holds or ())
    return holds + sorted({"third", "utm"} - set(holds)) if {"kali", "windows-desktop"} <= set(holds) else holds


@pytest.mark.parametrize("name", ["utm", "third"])
@pytest.mark.parametrize("net_first", [True, False])
def test_store_holds_lab_names_that_shut_each_other_out(both, tmp_path, monkeypatch, name, net_first):
    monkeypatch.setattr(resources, "reach", shuts_out)
    net, one, other = task(tmp_path, "net", "kali", "windows-desktop"), task(tmp_path, "one", name), task(tmp_path, "other", "scanner")
    first, second = (net, one) if net_first else (one, net)
    assert run(first) and not run(second) and run(other)
    assert first.id in second.data["queued_reason"] and second.data["waiting_for"] == [name]
    first.last_job.end("done", {"status": "done"})
    assert run(second)


def test_store_holds_lab_the_claim_itself_keeps_the_rule(on, tmp_path, monkeypatch):      # noqa: F811
    """Also a start that was not looked at before is refused, by single names in the table."""
    monkeypatch.setattr(resources, "reach", shuts_out)
    monkeypatch.setattr(resources, "blockers", lambda *a, **k: [])
    net = task(tmp_path, "net", "kali", "windows-desktop")
    j = run(net)
    assert held(on) == [(r, j.id, 1) for r in ("kali", "third", "utm", "windows-desktop")]
    assert on.admin("SELECT wants FROM jobs") == [(["kali", "third", "utm", "windows-desktop"],)]
    assert j.meta["holds"] == ["kali", "windows-desktop"]                       # what it was given is not what it shuts out
    utm, third = task(tmp_path, "one", "utm"), task(tmp_path, "two", "third")
    assert not run(utm) and not run(third)
    j.end("done", {"status": "done"})
    assert held(on) == [] and run(utm) and run(third)


class TestStoreHoldsLab(store_both.StoreOn, test_resources.ResBase):
    """With real commands and runners."""

    def test_store_holds_lab_two_machines_run_beside_each_other(self):
        k, _ = self.task("--hold", "kali", env={"FAKE_BEACON_WAIT_FILE": self.go("k")})
        w, _ = self.task("--hold", "windows-desktop,utm", env={"FAKE_BEACON_WAIT_FILE": self.go("k")})
        k2, p = self.task("--hold", "kali")
        self.assertEqual([t.status() for t in (k, w, k2)], ["running", "running", "queued"], p.stdout)
        self.assertEqual(names_held(), {"kali": [k.id], "utm": [w.id], "windows-desktop": [w.id]})
        self.release("k")
        self.wait_job(k)
        self.assertIn(f"started queued task {k2.id}", self.tick().stdout)
        for t in (w, k2):
            self.wait_job(t)
        self.assertEqual(names_held(), {})


class TestStoreHoldsLabFree(store_both.StoreOn, test_lab_third_machine.TestFreeMode):
    """The third machine, free mode and the lab tools without a hold: the tests of the files, with rows."""
    test_third_machine_the_run_board_names_a_bare_job = None    # the board's pages read files until step 4 of the design


class TestStoreHoldsLabOld(store_both.StoreOn, test_lab_third_machine.TestOldHolds):
    pass


def test_store_holds_lab_the_claim_keeps_tools_and_the_whole_lab_apart(on, tmp_path, monkeypatch):      # noqa: F811
    """Also starts that nobody looked at before: many with the tools beside each other, none beside the whole lab, and the table says why."""
    monkeypatch.setattr(resources, "blockers", lambda *a, **k: [])
    tools = [task(tmp_path, n) for n in ("one", "two")]
    for t in tools:
        t.update(allow_labhand=True)
    free = task(tmp_path, "free", "kali", "windows-desktop")
    assert run(tools[0]) and run(tools[1]) and not run(free)
    assert held(on) == sorted((resources.LOOSE, t.last_job.id, 1) for t in tools)
    assert names_held() == {resources.LOOSE: [t.id for t in tools]}
    assert jobs.holds_now(tools[0].last_job) == [] == resources.told(tools[0].last_job.meta)      # nobody gave it a hold
    for t in tools:
        t.last_job.end("done", {"status": "done"})
    assert held(on) == [] and run(free) and set(names_held()) == {*LAB, resources.WHOLE}
    assert resources.told(free.last_job.meta) == ["kali", "windows-desktop"]
    assert not run(tools[0]) and tools[0].status() == "queued"
    free.last_job.end("done", {"status": "done"})
    assert held(on) == [] and run(tools[0])


@pytest.mark.parametrize("free_first", [True, False])
def test_store_holds_lab_free_mode_takes_the_whole_of_each_machine(on, tmp_path, free_first):      # noqa: F811
    """An amount given for a machine leaves no room beside a task in free mode, however many the machine is set up for."""
    p = config.home() / "config.json"
    c = json.loads(p.read_text()) if p.exists() else {}
    p.write_text(json.dumps(dict(c, resources={"kali": {"capacity": 2, "unit": "job"}, "card": {"capacity": 9, "unit": "GB"}})))
    one, two = task(tmp_path, "one", "kali=1"), task(tmp_path, "two", "kali=1")
    assert run(one) and run(two)                                                    # without free mode the amount counts
    for t in (one, two):
        t.last_job.end("done", {"status": "done"})
    free, other = task(tmp_path, "free", "kali=1,windows-desktop", "card=4"), task(tmp_path, "other", "kali=1", "card=5")
    first, second = (free, other) if free_first else (other, free)
    assert run(first) and not run(second)
    assert "waiting for kali" in second.data["queued_reason"] and "card" not in second.data["queued_reason"]
    first.last_job.end("done", {"status": "done"})
    assert run(second)
    if not free_first:
        assert {r: n for r, _, n in held(on)}["card"] == 4                          # other amounts are kept


def test_store_holds_lab_two_free_tasks_give_the_same_reasons(both, tmp_path):
    a, b, c = (task(tmp_path, n, "kali", "windows-desktop") for n in "abc")
    assert run(a) and not run(b) and not run(c)
    assert b.data["waiting_for"] == sorted(LAB)
    assert b.data["queued_reason"] == "; ".join(f"waiting for {r} (held by {a.id}, job {a.last_job.id})" for r in resources.reach(["kali", "windows-desktop"]) if r in LAB)
    assert c.data["waiting_for"] == sorted(LAB) and "lab tools" not in c.data["queued_reason"]
    a.last_job.end("done", {"status": "done"})
    assert not run(c) and run(b)
