# -*- coding: utf-8 -*-
"""Mast audit fixtures for the Log tab tests: `ev` (one audit record) and `mast_task` (a `--mast` task whose
run holds `<run>/mast/audit/<session>.jsonl`). Core Log tests and the Mast plugin's tests share them, so no
core test imports a plugin test module."""
import json
from pathlib import Path

from ccbridge import jobs


def ev(i, **kw):
    rec = {"v": 1, "ts": f"2026-12-02T10:00:{i % 60:02d}.000+00:00", "session": "S1", "event": "call",
           "call": f"c{i}", "upstream": "labhand", "tool": "run_cmd", "channel": "untrusted"}
    rec.update(kw)
    return json.dumps(rec)


def mast_task(home, tid, repo, run, lines_by_session, mast_on=True):
    import plugin_checkouts
    mast = plugin_checkouts.mast("mast")    # the plugin's module: loaded only when a test writes Mast data
    d = home / "tasks" / tid
    d.mkdir(parents=True)
    jobs.write_json(d / "task.json", {"id": tid, "repo": str(repo), "beacon_run": str(run),
                                      **({"mast": {"policy": "p"}} if mast_on else {})})
    a = Path(mast.audit_dir(str(run)))
    a.mkdir(parents=True, exist_ok=True)
    for sess, lines in lines_by_session.items():
        (a / f"{sess}.jsonl").write_text("".join(x + "\n" for x in lines))
    return a
