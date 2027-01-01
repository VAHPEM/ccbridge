# -*- coding: utf-8 -*-
"""The two settings of Restart all: known, checked, and used by the restart."""
import json

import pytest

from ccbridge import bootinfo, config, startturn, stopall

KEYS = ("restart_all_spacing_s", "restart_all_mem_wait_s")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path))


def write(**kw):
    config.path().write_text(json.dumps(kw))


def test_restart_all_settings_defaults_are_the_codes():
    cfg = config.load()
    assert [cfg[k] for k in KEYS] == [10, 120] == [stopall.SPACING_S, stopall.MEM_WAIT_S]


def test_restart_all_settings_are_taken():
    write(restart_all_spacing_s=0, restart_all_mem_wait_s=2.5)
    assert [config.load()[k] for k in KEYS] == [0, 2.5]


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("bad", [-1, "5", True, None, [], float("nan"), float("inf")], ids=repr)
def test_restart_all_settings_are_checked(key, bad):
    write(**{key: bad})
    with pytest.raises(SystemExit, match=f"{key} must be a number of seconds >= 0"):
        config.load()


def test_restart_all_settings_the_restart_uses_them(monkeypatch):
    write(restart_all_spacing_s=3, restart_all_mem_wait_s=40)
    clock, turns = [1000.0], []
    monkeypatch.setattr(stopall, "_now", lambda: clock[0])
    monkeypatch.setattr(stopall, "_sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (False, "low"))
    assert stopall._memory(config.load()).startswith("memory low") and 1040 <= clock[0] < 1040 + stopall.MEM_POLL_S
    monkeypatch.setattr(bootinfo, "memory_ok", lambda cfg: (True, ""))
    monkeypatch.setattr(startturn, "turn", lambda s: turns.append(s) or 0)
    assert stopall._memory(config.load()) is None and turns == [3.0]
