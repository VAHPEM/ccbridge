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
    (real / "md0" / "md").mkdir()                                   # its level is not told
    return add


@pytest.mark.parametrize("rows, want", (
    ({"8:0": 100, "252:0": 100, "252:1": 100}, 100),                # disk, encryption, volume: one time
    ({"8:0": 100, "252:1": 90}, 100),                               # the one between is not listed
    ({"8:0": 1000, "252:0": 1}, 1000),                              # nearly all went to the partition without encryption
    ({"252:0": 100, "252:1": 90}, 100),                             # the disk is not listed: the lowest that is
    ({"8:0": 0, "252:0": 0}, 0),
    ({"8:0": 100}, 100),                                            # what is stacked on it is not listed: the disk counts
    ({"8:16": 50, "8:32": 50, "9:0": 50, "8:48": 7}, 57),           # a mirror writes twice what was written once
    ({"8:0": 100, "8:48": 7}, 107),
    ({"7:0": 40, "8:48": 60}, 60), ({"7:0": 40}, 40),
    ({"99:9": 5, "8:48": 7}, 12), ({}, 0)))                         # a device this machine does not know counts
def test_each_byte_counts_once(disks, rows, want):
    assert people_machine.once(rows) == want


def _raid(disks, tmp_path, name, level, *on):
    """A RAID `name` of `level` on the parts `on`; `disks`: the fixture's /sys."""
    disks(name, f"9:{name[2:]}", *on)
    (tmp_path / "devices" / name / "md").mkdir()
    (tmp_path / "devices" / name / "md" / "level").write_text(level + "\n")


@pytest.mark.parametrize("level, write, rows, want", (
    ("raid1", True, {"8:64": 1050, "8:80": 50, "9:5": 50}, 1050),        # 1000 beside the mirror, 50 through it: written twice
    ("raid1", False, {"8:64": 1030, "8:80": 20, "9:5": 50}, 1050),       # read once, from one of the two
    ("raid1", True, {"8:64": 50, "9:5": 50}, 50),                        # one member is listed
    ("raid1", True, {"8:64": 10, "8:80": 10, "9:5": 50}, None),          # the disks' rows do not have the mirror's bytes
    ("raid0", True, {"8:64": 1025, "8:80": 25, "9:5": 50}, 1050),
    ("raid5", True, {"8:64": 1050, "8:80": 50, "9:5": 50}, None),        # parity, and one disk is used beside it: cannot be told
    ("raid5", True, {"8:80": 75, "9:5": 50, "8:48": 7}, 57)))            # the disk that is listed holds nothing else
def test_a_raid_of_partitions(disks, tmp_path, level, write, rows, want):
    for name, number, parts in (("sde", "8:64", 2), ("sdf", "8:80", 1)):
        disks(name, number)
        for n in range(1, parts + 1):
            (tmp_path / "devices" / name / f"{name}{n}" / "holders").mkdir(parents=True)
            (tmp_path / "devices" / name / f"{name}{n}" / "partition").write_text(f"{n}\n")
    _raid(disks, tmp_path, "md5", level, "sde/sde2", "sdf/sdf1")
    assert people_machine.once(rows, write) == (people_machine.MIXED if want is None else want)


@pytest.mark.parametrize("state, slot, write, rows, want", (
    ("spare", "none", True, {"8:64": 10, "8:80": 10, "8:96": 50, "9:5": 10}, 60),       # 10 to the mirror, 50 beside its spare
    ("spare", "none", True, {"8:64": 10, "8:80": 10, "9:5": 10}, 10),
    ("spare", "none", True, {"8:96": 50, "9:5": 10}, 60),                               # of its disks only the spare's is listed
    ("spare", "none", False, {"8:96": 50, "9:5": 10}, 60),
    ("spare", "none", False, {"8:64": 7, "8:80": 3, "8:96": 50, "9:5": 10}, 60),
    ("spare", "2", True, {"8:64": 10, "8:80": 10, "8:96": 60, "9:5": 10}, 60),          # it is rebuilding: it gets the writes
    ("in_sync", "2", True, {"8:64": 10, "8:80": 10, "8:96": 60, "9:5": 10}, 60),
    ("faulty", "none", True, {"8:64": 10, "8:80": 10, "8:96": 54, "9:5": 10}, None),    # it failed on the way: how much it got is not known
    ("faulty", "none", False, {"8:64": 7, "8:80": 3, "8:96": 50, "9:5": 10}, 60)))
def test_a_hot_spare_is_no_mirror(disks, tmp_path, state, slot, write, rows, want):
    real = tmp_path / "devices"
    for name, number, parts in (("sde", "8:64", 1), ("sdf", "8:80", 1), ("sdg", "8:96", 2)):
        disks(name, number)
        for n in range(1, parts + 1):
            (real / name / f"{name}{n}" / "holders").mkdir(parents=True)
            (real / name / f"{name}{n}" / "partition").write_text(f"{n}\n")
    _raid(disks, tmp_path, "md5", "raid1", "sde/sde1", "sdf/sdf1", "sdg/sdg1")
    for part, st, sl in (("sde1", "in_sync", "0"), ("sdf1", "in_sync,write_mostly", "1"), ("sdg1", state, slot)):
        at = real / "md5" / "md" / f"dev-{part}"
        at.mkdir()
        (at / "state").write_text(st + "\n")
        (at / "slot").write_text(sl + "\n")
    assert people_machine.once(rows, write) == (people_machine.MIXED if want is None else want)


def test_raids_on_raids_and_of_lvm(disks, tmp_path):
    for i, name in enumerate(("sde", "sdf", "sdg", "sdh")):
        disks(name, f"8:{64 + 16 * i}")
    _raid(disks, tmp_path, "md1", "raid1", "sde", "sdf")
    _raid(disks, tmp_path, "md2", "raid1", "sdg", "sdh")
    _raid(disks, tmp_path, "md3", "raid0", "md1", "md2")
    rows = {"8:64": 30, "8:80": 30, "8:96": 20, "8:112": 20, "9:1": 30, "9:2": 20, "9:3": 50}
    assert people_machine.once(rows, True) == 50
    (tmp_path / "devices" / "md3" / "md" / "level").write_text("raid5\n")
    assert people_machine.once(rows, True) == people_machine.MIXED
    # LVM's own mirror: a hidden volume per disk, one volume on both
    for i, disk in enumerate(("sdi", "sdj")):
        disks(disk, f"8:{128 + 16 * i}")
        disks(f"dm-{4 + i}", f"252:{4 + i}", disk)
        (tmp_path / "devices" / f"dm-{4 + i}" / "dm").mkdir()
        (tmp_path / "devices" / f"dm-{4 + i}" / "dm" / "name").write_text(f"vg-lv_rimage_{i}\n")
    disks("dm-6", "252:6", "dm-4", "dm-5")
    rows = {"8:128": 50, "8:144": 50, "252:4": 50, "252:5": 50, "252:6": 50}
    assert people_machine.once(rows, True) == 50
    disks("dm-7", "252:7", "sdi")                                          # another volume on the first disk
    assert people_machine.once(dict(rows, **{"8:128": 60, "252:7": 10}), True) == people_machine.MIXED


def test_a_volume_on_a_loop_device(disks):
    disks("dm-8", "252:8", "loop0")
    assert people_machine.once({"7:0": 40, "252:8": 40}) == 40
    assert people_machine.once({"7:0": 40, "252:8": 40, "8:48": 60}) == 60


def test_traffic_that_cannot_be_told_is_not_known(monkeypatch):
    got = {"cpu": 1.0, "memory": 1, "read": people_machine.MIXED, "write": 5}
    monkeypatch.setattr(people_machine, "cgroup", lambda path: got)
    monkeypatch.setattr(people_machine, "began", lambda uid: NOW - 10)
    for prom in ({}, {("ana", "read"): people_machine.MIXED, ("ana", "write"): 5.0}):
        out = people_machine.use("ana", 4242, 86400, dict(config.DEFAULTS), prom, None, NOW)
        assert out["read"] == {"v": None, "why": people_machine.MIXED} and out["write"]["v"] == 5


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
