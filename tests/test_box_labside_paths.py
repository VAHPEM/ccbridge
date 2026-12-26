# -*- coding: utf-8 -*-
"""Which box gets the system bus (`labside.BUS`, `labside.BOOTED`) and the gate's folders (`labside.gate_folders`): only the paths
handed to bwrap are looked at, no box is started, so this also runs where none can stand. The real boxes: `test_box_labside.py`."""
import os

import pytest

from box_world import cfg, world  # noqa: F401  (world: a fixture)
from ccbridge import box, jobs, labside

REAL = (labside.BUS, labside.BOOTED)


@pytest.fixture
def job(world, monkeypatch):  # noqa: F811
    """A lab job; stand-ins for the two places, there on every machine."""
    w = world
    w.bus, w.booted = w.file(w.tmp / "sys" / "bus", ""), w.tmp / "sys" / "booted"
    w.booted.mkdir()
    monkeypatch.setattr(labside, "BUS", str(w.bus))
    monkeypatch.setattr(labside, "BOOTED", str(w.booted))
    d = w.H / "jobs" / "20260101-000000-x"
    d.mkdir(parents=True)
    w.job, w.run = jobs.Job(d), w.H / "run-x"
    w.run.mkdir()
    w.meta = {"id": d.name, "kind": "claude", "cwd": str(w.wt), "repo": str(w.repo), "allow_labhand": True, "beacon_run": str(w.run)}
    return w


def argv(b, w):
    return b.argv(str(w.wt), 9, lambda text: 8)


def lab_argv(w):
    return argv(labside.lab_box(w.job, w.meta, cfg(), {"command": str(w.user / "venvs" / "lab" / "bin" / "labhand-mcp")}), w)


def binds(a):
    return [tuple(a[i:i + 3]) for i, x in enumerate(a) if x in ("--bind", "--ro-bind", "--dev-bind")]


def test_the_lab_box_gets_the_bus_and_the_folder(job):
    assert REAL == ("/run/dbus/system_bus_socket", "/run/systemd/system")
    got = binds(lab_argv(job))
    bus, booted = os.path.realpath(job.bus), os.path.realpath(job.booted)
    assert ("--bind", bus, bus) in got and ("--ro-bind", booted, booted) in got


def test_the_lab_box_gets_nothing_else_of_run(job, monkeypatch):
    monkeypatch.setattr(labside, "BUS", REAL[0])
    monkeypatch.setattr(labside, "BOOTED", REAL[1])
    may = {*REAL, box.HOLDS["libvirt"], os.path.realpath(box.HOLDS["libvirt"]), os.path.realpath("/etc/resolv.conf")}
    shown = {p for _, src, dest in binds(lab_argv(job)) for p in (src, dest) if box.under(p, "/run")}
    assert shown <= may, shown - may


def test_a_machine_without_them_still_gets_a_lab_box(job):
    job.bus.unlink()
    job.booted.rmdir()
    assert not [x for x in lab_argv(job) if str(job.tmp / "sys") in x]


def others(w):
    """{name: box} of every box that is not the lab's."""
    c = cfg()
    held = dict(w.meta, allow_labhand=False, mast=None, holds=sorted(box.HOLDS))
    return {"worker of a lab job": box.worker(w.job, w.meta, c, None, labside.Lab(w.job, w.meta, c)),
            "worker with holds": box.worker(w.job, held, c), "verify": box.checked(c, str(w.wt)),
            "beacon's helper": box.helper(c, str(w.wt), str(w.run)), "suite": box.suite(c, str(w.wt)),
            "REQ run": box.reqbg(c, str(w.wt), str(w.run))}


def test_no_other_box_gets_them(job):
    w = job
    for name, b in others(w).items():
        a = argv(b, w)
        assert str(w.wt) in a, name
        assert not [x for x in a if str(w.tmp / "sys") in x or x in REAL], name


def test_gate_folders_are_bound_in_the_lab_box_alone(job):
    w = job
    mine = [w.H / "mast-stage" / "aaa", w.H / "lab-quarantine" / "bbb"]
    for d in mine:
        d.mkdir(parents=True)
        (d.parent / "neighbour").mkdir()
    copy = w.file(w.run / "mast" / "policy.toml", f'[gate]\nstage = "{mine[0]}"\nquarantine = "{mine[1]}"\n')
    w.meta["mast"] = {"bin": "m", "policy": "p"}

    def of(a):
        return {x for x in a if any(box.under(x, str(d.parent)) for d in mine)}
    a = lab_argv(w)
    assert {("--bind", str(d), str(d)) for d in mine} <= set(binds(a)) and of(a) == {str(d) for d in mine}
    for name, b in others(w).items():
        assert not of(argv(b, w)), name
    assert all(box.secret(d) for d in mine)         # so no setting and no `--add-dir` opens them to a worker
    for text in ("", '[audit]\npath = "x"\n', None):           # strict mode; no copy at all: the box as before
        copy.unlink() if text is None else copy.write_text(text)
        assert not of(lab_argv(w))
