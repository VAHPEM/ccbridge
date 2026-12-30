# -*- coding: utf-8 -*-
"""Processor, memory, disk and cards of a person (`people_machine`) and the host's file of sign-ins and grants (`people_events`). Control groups are folders made
here, Prometheus and nvidia-smi recorded answers; a real group with a known load: `test_people_scope.py`."""
import json
import os
import time

import pytest

from ccbridge import config, machine_local, people_config, people_events, people_machine

CFG = dict(config.DEFAULTS, prometheus_url="", person_home_metric="person_home_bytes")


@pytest.fixture
def began(monkeypatch):
    """What systemd says of the slice's beginning: `began(seconds ago)`, None: nothing."""
    def say(ago):
        out = "ActiveEnterTimestamp=" + (f"@{int(time.time() - ago)}" if ago is not None else "") + "\n"
        monkeypatch.setattr(machine_local, "_out", lambda argv: out if argv[:3] == ["systemctl", "show", "user-4242.slice"] else None)
    say(60)
    return say


@pytest.fixture
def slice_(tmp_path, monkeypatch, began):
    monkeypatch.setattr(people_machine, "CGROUP", str(tmp_path))
    people_machine._seen.clear()
    d = tmp_path / "user.slice" / "user-4242.slice"
    d.mkdir(parents=True)

    def write(cpu, memory=5000, io="8:0 rbytes=100 wbytes=20 rios=1\n8:16 rbytes=11 wbytes=2\n"):
        (d / "cpu.stat").write_text(f"usage_usec {int(cpu * 1e6)}\nuser_usec 1\n")
        (d / "memory.current").write_text(f"{memory}\n")
        (d / "io.stat").write_text(io)
    write(10)
    return write


def use(prom=None, why=people_machine.OFF, clock=time.monotonic, seconds=86400, cfg=CFG):
    return people_machine.use("ana", 4242, seconds, cfg, prom or {}, why, time.time(), clock)


def test_the_files_of_the_slice(slice_):
    a = use(clock=lambda: 100.0)
    assert a["cpu_now"]["v"] is None and "two looks" in a["cpu_now"]["why"]
    slice_(25)
    b = use(clock=lambda: 110.0)
    assert b["cpu_now"] == {"v": 1.5} and b["memory_now"] == {"v": 5000}
    assert (b["cpu"]["v"], b["read"]["v"], b["write"]["v"]) == (25.0, 111, 22) and 55 < time.time() - b["cpu"]["since"] < 90      # it is younger than the window: its own count
    assert b["memory_peak"]["v"] is None and "Prometheus" in b["memory_peak"]["why"]


def test_an_older_slice_without_prometheus_is_not_known(slice_, began):
    began(90000)                                                                 # the slice began before the window
    got = use()
    assert all(got[k]["v"] is None and "is of longer than this" in got[k]["why"] for k in ("cpu", "read", "write"))


def test_a_slice_whose_folder_changed_is_not_younger(slice_, began):
    """Its folder is new here, and a session that comes makes it newer still: only systemd's word counts."""
    os.mkdir(os.path.join(people_machine.folder(4242), "session-9.scope"))
    for ago, why in ((90000, "is of longer"), (None, "systemd does not say")):
        began(ago)
        got = use()
        assert all(got[k]["v"] is None and why in got[k]["why"] for k in ("cpu", "read", "write")), ago


def test_systemd_is_not_asked_when_prometheus_knows(slice_, monkeypatch):
    monkeypatch.setattr(people_machine, "began", lambda uid: pytest.fail("asked"))
    assert use({("ana", k): 7.0 for k in ("cpu", "read", "write")})["cpu"] == {"v": 7.0}


def test_what_systemd_says(monkeypatch):
    for text, want in (("ActiveEnterTimestamp=@1766600583\n", 1766600583), ("ActiveEnterTimestamp=\n", None), ("ActiveEnterTimestamp=@0\n", None),
                       ("ActiveEnterTimestamp=Thu 2026-12-24 19:23:03 UTC\n", None), ("", None), (None, None)):
        monkeypatch.setattr(machine_local, "_out", lambda argv, _t=text: _t)
        assert people_machine.began(4242) == want, text


def test_a_person_who_is_not_signed_in(slice_):
    got = people_machine.use("bo", 4243, 86400, CFG, {("bo", "cpu"): 7.0, ("bo", "home"): 9e9}, None, time.time())
    assert got["cpu_now"]["v"] is None and "not signed in" in got["cpu_now"]["why"] and got["cpu"] == {"v": 7.0} and got["home"] == {"v": 9000000000}


def test_prometheus_is_asked_by_slice_and_home_by_the_settings_name():
    q = people_machine.queries(4242, "ana", 604800, dict(CFG, person_home_metric="host_home", person_limit_metric="host_limit"))
    assert q["cpu"] == 'sum(increase(container_cpu_usage_seconds_total{id="/user.slice/user-4242.slice"}[604800s]))'
    assert q["home"] == 'max(host_home{person="ana"})' and q["limit"] == 'max(host_limit{person="ana"})'
    assert set(people_machine.queries(None, "ana", 1, dict(CFG, person_limit_metric=""))) == {"home"}


def test_what_the_slice_does_not_count(slice_):
    os.remove(os.path.join(people_machine.folder(4242), "io.stat"))
    assert "IOAccounting" in use()["read"]["why"]


def test_cards_by_the_owner_of_the_process(monkeypatch):
    monkeypatch.setattr(people_machine, "owner", {10: 4242, 11: 4242, 12: 7}.get)
    held = [("u-1", 10, 1000), ("u-0", 11, 5), ("u-1", 12, 900), ("u-1", 13, 77)]
    names = {"u-0": (0, "Card A"), "u-1": (1, "Card B")}
    assert [(c["card"], c["ram"]) for c in people_machine.cards(4242, held, names)["v"]] == [(0, 5), (1, 1000)]
    assert people_machine.cards(5, held, names) == {"v": []}
    assert people_machine.cards(4242, None, names)["v"] is None and people_machine.cards(4242, [("u-0", 10, None)], names)["v"] is None


def test_the_recorded_answer_of_nvidia_smi(monkeypatch):
    monkeypatch.setattr(machine_local, "_out", lambda argv: "GPU-aa, 4242, 20480\nGPU-bb, 17, [N/A]\nnonsense\n")
    assert people_machine._apps() == [("GPU-aa", 4242, 20480 * 1048576), ("GPU-bb", 17, None)]


def test_the_settings_are_checked():
    for bad in ({"people_page": 1}, {"people_events": "events"}, {"person_home_metric": 'x{y="1"}'}, {"person_limit_command": "a\nb"}, {"person_limit_metric": 3}):
        with pytest.raises(SystemExit):
            people_config.check_config(dict(CFG, **bad))
    people_config.check_config(CFG)


# --- the host's file ------------------------------------------------------------------------------------------------------------
NOW = 1_800_000_000


def events(tmp_path, data, **kw):
    d = tmp_path / "ev"
    d.mkdir(exist_ok=True, mode=0o755)
    f = d / "events.jsonl"
    f.write_bytes(data if isinstance(data, bytes) else "".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in data).encode())
    os.chmod(f, 0o644)
    return f, people_events.read(str(f), {"acc": "ana"}, NOW, **kw)


GOOD = {"at": NOW - 50, "person": "acc", "kind": "sign-in", "what": "key", "from": "198.51.100.7"}


def test_a_broken_line_hides_no_other(tmp_path):
    bad = ["{", "[" * 3000, "[]", "7", '{"at": NaN}', dict(GOOD, at="soon"), dict(GOOD, at=True), dict(GOOD, at=NOW + 9999), dict(GOOD, at=1e400), dict(GOOD, kind="other"), dict(GOOD, kind=["grant"]),
           dict(GOOD, person=5), dict(GOOD, person="../x"), dict(GOOD, what="x" * 201), dict(GOOD, what={"a": 1}), dict(GOOD, pad="x" * 5000), "\x00\x01"]
    _, (rows, n, why) = events(tmp_path, [GOOD, *bad, "", dict(GOOD, at=NOW - 20, kind="grant", what="a\x1b[31m\nb"), dict(GOOD, at=NOW - 90 * 86400)])
    assert why is None and n == len(bad) and [e["at"] for e in rows["ana"]] == [NOW - 20, NOW - 50]
    assert "\x1b" not in rows["ana"][0]["what"] and "\n" not in rows["ana"][0]["what"] and list(rows) == ["ana"]


def test_only_the_end_of_a_long_file_is_read_and_fifty_rows_shown(tmp_path):
    lines = [dict(GOOD, at=NOW - 100000 + i) for i in range(20000)]
    _, (rows, n, why) = events(tmp_path, lines)
    assert why is None and n == 0 and len(rows["ana"]) == people_events.SHOWN and rows["ana"][0]["at"] == NOW - 100000 + 19999


def test_a_file_that_others_can_write_is_refused(tmp_path):
    f, _ = events(tmp_path, [GOOD])
    os.chmod(f, 0o666)
    assert people_events.read(str(f), {}, NOW)[0] == {} and "written by others" in people_events.read(str(f), {}, NOW)[2]
    os.chmod(f, 0o644)
    os.chmod(f.parent, 0o777)
    assert "folder" in people_events.read(str(f), {}, NOW)[2]
    os.chmod(f.parent, 0o755)
    link, fifo = f.parent / "link", f.parent / "fifo"
    link.symlink_to(f)
    os.mkfifo(fifo)
    for p in (link, fifo, f.parent, f.parent / "none"):
        rows, _, why = people_events.read(str(p), {}, NOW)
        assert rows == {} and why, p
    assert people_events.read(str(f), {"acc": "ana"}, NOW)[2] is None
    assert "no file" in people_events.read("", {}, NOW)[2]
