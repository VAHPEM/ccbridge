# -*- coding: utf-8 -*-
"""Log tab row helpers shared by the streams (logread re-exports them): `text` cuts a field, `parsed` turns one JSON
line into a row or one "bad" row, `mast_hook` calls a Mast `log_*` hook through `ext` and never crashes the tab."""
import json

from . import ext

FIELD_MAX = 300
NO_MAST = "Mast plugin not available"


def text(v, cap=FIELD_MAX):
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= cap else s[:cap] + f" …(cut, {len(s) - cap} more chars)"


def parsed(raw, fields):
    """`fields(record)` of one JSON line; else (no object, RecursionError too): one "bad" row, never a failed page."""
    try:
        rec = json.loads(raw.decode("utf-8", "replace"))
        if isinstance(rec, dict):
            return fields(rec)
    except (ValueError, TypeError, RecursionError):
        pass
    return {"bad": True, "text": text(raw.decode("utf-8", "replace"))}


def mast_hook(name, *a):
    """A Mast `log_*` hook -> (value, "") or (None, why): plugin absent, broken or raising, never a crash."""
    try:
        return (ext.call("mast", name, *a), "") if ext.mast() else (None, ext.status("mast")[1])
    except Exception as e:  # noqa: BLE001 - a broken plugin shows one row, never fails the tab
        return None, f"{name} failed: {type(e).__name__}"
