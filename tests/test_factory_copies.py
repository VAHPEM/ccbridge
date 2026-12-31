# -*- coding: utf-8 -*-
"""What `store check` and `doctor` say of root's daily base backup and monthly drill once the core has its own account (`store_rootcopy`): for every
person, without Docker. The program that writes it: `test_factory_backup.py`."""
import json
import time
from pathlib import Path

import pytest

from ccbridge import corehome, store_backup, store_rootcopy


@pytest.fixture
def seen(tmp_path, monkeypatch):
    units = tmp_path / "units"
    units.mkdir()
    for n in ("backup", "drill"):
        (units / f"factory-{n}.timer").write_text("")
    monkeypatch.setattr(store_rootcopy, "UNITS", units)
    monkeypatch.setattr(store_rootcopy, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(corehome, "account", lambda: "factory")
    monkeypatch.setattr(store_backup.cli_store, "_run", lambda *a, **k: pytest.fail("Docker was asked"))

    def say(**state):
        if state:
            store_rootcopy.STATE.write_text(json.dumps(state))
        return {name: (level, text) for level, name, text in store_backup.rows()}
    say.units = units
    return say


def ran(hours, ok=True, good=None, **more):
    at = time.time() - hours * 3600
    return dict({"at": at, "ok": ok, "text": "words", "good": at if ok else good}, **more)


def test_factory_copies_check_says_what_is_too_old(seen):
    assert {k: v[0] for k, v in seen(backup=ran(3, free=1e12), drill=ran(24 * 39)).items()} == {"base backup": "OK", "restore drill": "OK"}
    got = seen(backup=ran(27), drill=ran(24 * 41))
    assert got["base backup"][0] == got["restore drill"][0] == "WARN" and "systemctl start factory-backup" in got["base backup"][1] and "41 days ago" in got["restore drill"][1]
    got = seen(backup=ran(1, ok=False, good=time.time() - 50 * 3600), drill=ran(1, ok=False))
    assert got["base backup"][0] == "FAIL" and "words; the last good one was 50 h ago" in got["base backup"][1] and "no good one yet" in got["restore drill"][1]


def test_factory_copies_check_without_a_run_a_timer_or_a_whole_file(seen):
    assert {v[0] for v in seen().values()} == {"WARN"}
    store_rootcopy.STATE.write_text("{")
    assert {v[0] for v in seen().values()} == {"FAIL"}
    store_rootcopy.STATE.write_text('{"backup": 3, "drill": {"good": "x", "at": true}}')
    assert {v[0] for v in seen().values()} == {"WARN"}
    (seen.units / "factory-drill.timer").unlink()
    level, text = seen(backup=ran(1), drill=ran(1))["restore drill"]
    assert level == "WARN" and "nobody takes it" in text and "switch.sh" in text


def test_factory_copies_check_without_a_backup_before_the_switch(seen):
    """`switch.sh` brings no timer then, so the row must not send the administrator to that command as the cure."""
    for n in ("backup", "drill"):
        (seen.units / f"factory-{n}.timer").unlink()
    got = seen()
    assert set(got) == {"base backup", "restore drill"}
    for level, text in got.values():
        assert level == "WARN" and "nobody takes it" in text and "switch.sh again" not in text
        assert "only where a backup ran before the switch" in text and "Where none ran it does not help" in text
    title = store_rootcopy.NO_TIMER.split('"')[1]
    doc = (Path(__file__).resolve().parent.parent / "docs" / "design" / "STORE.md").read_text(encoding="utf-8")
    assert f"**{title}.**" in doc, "the row names a passage that is not there"


def test_factory_copies_check_says_when_the_disk_is_full(seen):
    assert seen(backup=ran(1, free=2e10), drill=ran(1))["folder"][0] == "WARN"
    assert seen(backup=ran(1, free=1e9), drill=ran(1))["folder"][0] == "FAIL"


def test_factory_copies_a_person_without_a_backup_of_their_own_is_told_too(seen, monkeypatch, capsys):
    """A second person never ran `store backup`; the check and doctor answer all the same."""
    monkeypatch.setattr(store_backup, "settings", dict)
    seen(backup=ran(27), drill=ran(1))
    assert store_backup.cmd_check(None) == 1
    assert "WARN base backup" in capsys.readouterr().out
    told = []
    store_backup.doctor_rows({"store": "on"}, lambda *a: told.append(a))
    assert [(lv, n) for lv, n, _ in told] == [("WARN", "store backup: base backup"), ("OK", "store backup: restore drill")]


def test_factory_copies_with_one_account_all_is_as_before(monkeypatch):
    monkeypatch.setattr(corehome, "account", lambda: "")
    monkeypatch.setattr(store_backup, "settings", dict)
    monkeypatch.setattr(store_rootcopy, "rows", lambda: pytest.fail("root's file was read"))
    told = []
    store_backup.doctor_rows({"store": "off"}, lambda *a: told.append(a))
    assert told == []
    with pytest.raises(store_backup.store.StoreError):
        store_backup.cmd_check(None)
