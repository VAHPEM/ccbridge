# -*- coding: utf-8 -*-
"""The store's daily base backup and monthly drill once the core has an account of its own (docs/design/STORE.md 8.1), for `store check` and `doctor`.

Neither the core nor a person has Docker then: two timers of root run `deploy/factory/ccb-backup.py`, which `switch.sh` installed. That program writes how
each run ended into `STATE`, a file of root's that everybody reads; this module only says what is in it, and since when nothing new is."""
import json
import time
from pathlib import Path

from . import store_backup

STATE = Path("/var/lib/ccb-backup/state.json")
UNITS = Path("/etc/systemd/system")
NAMES = {"backup": "base backup", "drill": "restore drill"}
NO_TIMER = ("root's timer for it is not there, so nobody takes it. deploy/factory/switch.sh brings it only where a backup ran before the switch: then the administrator "
            "repeats that command with the same words. Where none ran it does not help: docs/design/STORE.md 8.1, \"Switched without a backup\"")


def _late(name):
    return store_backup.LATE_H * 3600 if name == "backup" else store_backup.DRILL_DAYS * 86400


def _read():
    """-> (what root's program wrote, why it cannot be read or "")."""
    try:
        d = json.loads(STATE.read_text(encoding="utf-8"))
        return (d, "") if isinstance(d, dict) else ({}, "it is damaged")
    except FileNotFoundError:
        return {}, ""
    except (OSError, ValueError) as e:
        return {}, getattr(e, "strerror", None) or "it is damaged"


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def rows():
    """[(level, name, text)]: the last copy and the last drill, and the room on the backup's disk."""
    state, why = _read()
    for name, what in NAMES.items():
        unit = f"factory-{name}"
        start, d = f"the administrator looks with journalctl -u {unit} and starts it with systemctl start {unit}", state.get(name)
        d = d if isinstance(d, dict) else {}
        good, at = _number(d.get("good")), _number(d.get("at"))
        last = f"the last good one was {store_backup._ago(good)}" if good is not None else "no good one yet"
        if not (UNITS / f"{unit}.timer").exists():
            yield "WARN", what, NO_TIMER
        elif why:
            yield "FAIL", what, f"{STATE} cannot be read ({why}): {start}"
        elif at is not None and d.get("ok") is not True:
            yield "FAIL", what, f"failed {store_backup._ago(at)}: {d.get('text')}; {last}: {start}"
        elif good is None or time.time() - good > _late(name):
            yield "WARN", what, f"{last}: {start}"
        else:
            yield "OK", what, f"{store_backup._ago(good)}: {d.get('text')}"
    b = state.get("backup")
    free = _number(b.get("free")) if isinstance(b, dict) else None
    if free is not None and free < store_backup.FREE_LOW:
        yield "FAIL" if free < store_backup.FREE_MIN else "WARN", "folder", (f"{free / 1e9:.0f} GB free on the backup's disk at the last run: the administrator "
                                                                         "removes the oldest full copy (docs/design/STORE.md 8.1)")
