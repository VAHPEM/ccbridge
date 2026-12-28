# -*- coding: utf-8 -*-
"""`deploy/factory/ccb-helper.py` (docs/design/STORE.md 3.2): fixed verbs, the caller from the kernel, what somebody else holds is not touched. `virsh`
and `systemctl` are stand-ins that write down their arguments."""
import importlib.util
import json
import os
import socket
import threading
from pathlib import Path

import pytest

FILE = Path(__file__).resolve().parent.parent / "deploy" / "factory" / "ccb-helper.py"


@pytest.fixture
def h(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("ccb_helper", FILE)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    log = tmp_path / "log"
    for name in ("virsh", "systemctl"):
        p = tmp_path / name
        p.write_text(f'#!/bin/sh\nfor a in {name} "$@"; do printf "%s\\n" "$a"; done >>"{log}"\necho "---" >>"{log}"\n[ ! -f "{tmp_path}/fail" ] || {{ echo broken >&2; exit 1; }}\n')
        p.chmod(0o755)
    cfg = tmp_path / "helper.json"
    cfg.write_text(json.dumps({"machines": {"box1": {"domain": "lab-box1", "hold": "kali"}, "box2": {}, "bad": {"domain": "--all"}},
                               "models": {"llm": {"unit": "llm.service", "hold": "card"}, "evil": {"unit": "../x"}}}))
    cfg.chmod(0o600)
    monkeypatch.setattr(m, "VIRSH", (str(tmp_path / "virsh"),))
    monkeypatch.setattr(m, "SYSTEMCTL", (str(tmp_path / "systemctl"),))
    monkeypatch.setattr(m, "CONFIG", str(cfg))
    m.calls = lambda: [x.strip().splitlines() for x in log.read_text().split("---\n") if x.strip()] if log.exists() else []
    m.tmp = tmp_path
    return m


def core(person="bo", held=(), seen=None):
    def ask(uid, hold):
        if seen is not None:
            seen.append((uid, hold))
        return {"person": person, "held": list(held)}
    return ask


def test_factory_helper_each_verb_is_one_fixed_command(h):
    for op in ("start", "stop", "snapshot", "revert"):
        assert h.serve_one(1001, ["lab", op, "box1"], core()) == (True, "done")
    for op in ("start", "stop"):
        assert h.serve_one(1001, ["model", op, "llm"], core())[0]
    c = h.calls()
    assert c[0] == ["virsh", "start", "--domain", "lab-box1"] and c[1] == ["virsh", "destroy", "--domain", "lab-box1"]
    assert c[2][:5] == ["virsh", "snapshot-create-as", "--domain", "lab-box1", "--name"] and c[2][5].startswith("ccb-20") and c[2][6] == "--atomic"
    assert c[3] == ["virsh", "snapshot-revert", "--domain", "lab-box1", "--current"]
    assert c[4:] == [["systemctl", "start", "--", "llm.service"], ["systemctl", "stop", "--", "llm.service"]]


@pytest.mark.parametrize("words", [["lab", "undefine", "box1"], ["lab", "start", "--all"], ["lab", "start", "box1; id"], ["lab", "start", "box3"], ["model", "restart", "llm"],
                                   ["virsh", "start", "box1"], ["lab", "start"], ["lab", "start", "box1", "x"], "lab", {"a": 1}, ["lab", "start", 1], ["lab", ["start"], "box1"],
                                   ["lab", "start", "bad"], ["model", "start", "evil"], ["lab", "start", "box1\n"], [["lab"], "start", "box1"], None])
def test_factory_helper_anything_else_is_refused(h, words):
    with pytest.raises(h.No):
        h.serve_one(1001, words, core())
    assert h.calls() == []


def test_factory_helper_what_somebody_else_holds_is_not_touched(h):
    seen = []
    with pytest.raises(h.No, match="held by a job of ve"):
        h.serve_one(1001, ["lab", "stop", "box1"], core(held=["ve", "bo"], seen=seen))
    assert seen == [(1001, "kali")] and h.calls() == []             # asked by the name the core knows
    with pytest.raises(h.No, match="held by a job of ve"):
        h.serve_one(1001, ["model", "stop", "llm"], core(held=["ve"]))
    assert h.serve_one(1001, ["lab", "stop", "box1"], core(held=["bo"]))[0]         # one's own job
    assert h.serve_one(1001, ["model", "state", "llm"], core(held=["ve"]))[0]       # it only reads


def test_factory_helper_nobody_and_a_silent_core_are_a_no(h, monkeypatch):
    with pytest.raises(h.No, match="paused"):
        h.serve_one(1001, ["lab", "stop", "box1"], lambda u, n: {"person": None, "why": "bo is paused", "held": []})
    monkeypatch.setattr(h, "APP", str(h.tmp / "gone"))
    with pytest.raises(h.No, match="does not say"):
        h.serve_one(1001, ["lab", "stop", "box1"])
    assert h.calls() == []


def test_factory_helper_the_list_must_be_roots_alone(h):
    os.chmod(h.CONFIG, 0o666)
    with pytest.raises(h.No, match="alone to write"):
        h.serve_one(1001, ["lab", "start", "box1"], core())
    os.unlink(h.CONFIG)
    with pytest.raises(h.No, match="has written no machine"):
        h.serve_one(1001, ["lab", "start", "box1"], core())
    assert h.calls() == []


def talk(h, data, ask):
    a, b = socket.socketpair()
    t = threading.Thread(target=h.answer, args=(b, ask))
    t.start()
    with a:
        a.sendall(data)
        got = json.loads(a.recv(65536))
    t.join(10)
    b.close()
    return got


def test_factory_helper_the_kernel_says_who_asks(h):
    seen = []
    assert talk(h, b'["lab", "start", "box2"]\n', core(seen=seen)) == {"ok": True, "text": "done"}
    assert seen == [(os.getuid(), "box2")]
    for bad in (b"x\n", b'{"uid": 0}\n', b"[" * 900 + b"\n", b"a" * 1500):
        assert talk(h, bad, core())["ok"] is False
    (h.tmp / "fail").write_text("")
    assert talk(h, b'["lab", "start", "box2"]\n', core()) == {"ok": False, "text": "broken"}
