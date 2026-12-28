# -*- coding: utf-8 -*-
"""The People page where two things meet: slots that change at the same moment, a name that is an account and an id, and disk traffic of devices that are
stacked on each other."""
import json
import os
import threading
import time

import pytest

from test_approvals_who import world  # noqa: F401  (a fixture)
from test_people_act import act
from test_people_who import as_, slots, two  # noqa: F401  (a fixture)
from ccbridge import config, people_events, people_machine, store, store_people, webmachine

NOW = 1_800_000_000


# --- two changes of the slots at the same moment -------------------------------------------------------------------------------
def test_a_share_at_the_same_moment_is_not_overwritten(two):  # noqa: F811
    said = []
    page = threading.Thread(target=lambda: said.append(act(two, action="slots", person="bo", slots=3, had=0)))
    with store.writer("ve").transaction() as tx:
        store_people.set_slots(tx, {"bo": 7}, "ve")
        page.start()
        end = time.monotonic() + 20                                 # until the click waits for this transaction
        while not two.db.admin("SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"):
            assert time.monotonic() < end and not said, said
            time.sleep(0.02)
    page.join(20)
    assert said and said[0][0] == 409 and "changed since" in json.dumps(said[0][1]) and slots(two)["bo"] == 7
    assert act(two, action="slots", person="bo", slots=3, had=7)[0] == 200 and slots(two)["bo"] == 3


# --- the names in the host's file --------------------------------------------------------------------------------------------------
def event(name, **kw):
    return json.dumps(dict({"at": NOW - 50, "person": name, "kind": "sign-in"}, **kw)) + "\n"


def person(pid, account=""):
    return {"id": pid, "account": account}


def test_an_account_goes_before_an_id_and_nobody_is_dropped(tmp_path):
    f = tmp_path / "events.jsonl"
    f.write_text(event("bo", what="account") + event("ana", what="id") + event("cy") + event("x-bo"))
    os.chmod(f, 0o644)
    os.chmod(tmp_path, 0o755)
    who = people_events.names([person("ana", "bo"), person("bo", "x-bo")])      # Ana's account has the name of Bo's id
    rows, bad, why = people_events.read(str(f), who, NOW)
    assert why is None and bad == 1 and sorted(e["what"] for e in rows["ana"]) == ["account", "id"] and len(rows["bo"]) == 1 and set(rows) == {"ana", "bo"}


def test_the_account_of_this_home_without_one_on_record():
    assert people_events.names([person("ve"), person("bo", "x-bo")], ("ve", "me")) == {"ve": "ve", "bo": "bo", "me": "ve", "x-bo": "bo"}
    assert people_events.names([person("ve"), person("bo", "me")], ("ve", "me"))["me"] == "bo"       # on record goes first


def test_the_page_drops_a_name_that_nobody_has(two, tmp_path):  # noqa: F811
    d = tmp_path / "host"
    d.mkdir(mode=0o755)
    f, now = d / "events.jsonl", int(time.time())
    f.write_text(event("bo", at=now - 5) + event("stranger", at=now - 5))
    os.chmod(f, 0o644)
    config.save({"people_events": str(f)})
    _, doc = as_(two, "ve")
    assert doc["events"] == {"why": None, "bad": 1} and {p["id"]: len(p["events"]) for p in doc["people"]} == {"bo": 1, "ve": 0}


# --- disk traffic of stacked devices -----------------------------------------------------------------------------------------------
@pytest.fixture
def disks(tmp_path, monkeypatch):
    """A /sys of a disk sda (8:0) with two partitions, encryption on the second (dm-0) and a volume on it (dm-1), a RAID of sdb and sdc (md0), a disk sdd and a loop device."""
    monkeypatch.setattr(people_machine, "SYS", str(tmp_path))
    real, by_no, by_name = tmp_path / "devices", tmp_path / "dev" / "block", tmp_path / "class" / "block"
    by_no.mkdir(parents=True)
    by_name.mkdir(parents=True)

    def add(name, number, *on):
        at = real / name
        (at / "holders").mkdir(parents=True)
        (by_no / number).symlink_to(at)
        (by_name / name).symlink_to(at)
        for d in on:
            (real / d / "holders" / name).symlink_to(at)
    add("sda", "8:0")
    for n in (1, 2):
        (real / "sda" / f"sda{n}" / "holders").mkdir(parents=True)
        (real / "sda" / f"sda{n}" / "partition").write_text(f"{n}\n")
    add("dm-0", "252:0", "sda/sda2")
    add("dm-1", "252:1", "dm-0")
    for name, number in (("sdb", "8:16"), ("sdc", "8:32"), ("sdd", "8:48"), ("loop0", "7:0")):
        add(name, number)
    add("md0", "9:0", "sdb", "sdc")


@pytest.mark.parametrize("rows, want", (
    ({"8:0": 100, "252:0": 100, "252:1": 100}, 100),                # disk, encryption, volume: one time
    ({"8:0": 100, "252:1": 90}, 90),                                # the one between is not listed
    ({"8:0": 100}, 100),                                            # what is stacked on it is not listed: the disk counts
    ({"8:16": 50, "8:32": 50, "9:0": 50, "8:48": 7}, 57),           # a mirror writes twice what was written once
    ({"8:0": 100, "8:48": 7}, 107),
    ({"7:0": 40, "8:48": 60}, 60), ({"7:0": 40}, 40),
    ({"99:9": 5, "8:48": 7}, 12), ({}, 0)))                         # a device this machine does not know counts
def test_each_byte_counts_once(disks, rows, want):
    assert people_machine.once(rows) == want


def test_the_slice_and_prometheus_count_the_same(disks, tmp_path, monkeypatch):
    g = tmp_path / "group"
    g.mkdir()
    (g / "cpu.stat").write_text("usage_usec 1\n")
    (g / "io.stat").write_text("8:0 rbytes=100 wbytes=20 rios=1 wios=1 dbytes=0 dios=0\n252:0 rbytes=100 wbytes=20 rios=1\n7:0 8:48 rbytes=7 wbytes=1 cost.usage=3\n9:0\n")
    got = people_machine.cgroup(str(g))
    assert (got["read"], got["write"]) == (107, 21)

    def query(base, path, args, timeout):
        rows = {"/dev/sda": "100", "/dev/dm-0": "100", "/dev/sdd": "7", "": "NaN"} if "container_fs_reads" in args["query"] else {}
        return [{"metric": {"device": d}, "value": [NOW, v]} for d, v in rows.items()]
    monkeypatch.setattr(webmachine, "query", query)
    prom, why = people_machine.ask([("ana", 4242)], 86400, dict(config.DEFAULTS, prometheus_url="http://127.0.0.1:9090"))
    assert why is None and prom == {("ana", "read"): 107.0}         # no row at all: not known, never 0
