# -*- coding: utf-8 -*-
"""`tests/tools/pane_wakes.py`: wakes per merged task from `wakes.jsonl` and the task records."""
import importlib.util
import json
import types
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location("pane_wakes", Path(__file__).resolve().parent / "tools" / "pane_wakes.py")
pw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pw)


def task(repo, day, **more):
    return types.SimpleNamespace(data=dict({"repo": f"/r/{repo}", "merged": True, "finished": f"2026-12-{day}T10:00:00"}, **more))


def test_count(tmp_path):
    (tmp_path / "watch").mkdir()
    noon = pw.epoch("2026-12-30T12:00:00")
    rows = [(noon, "shop/p1", 1, 0, 2), (noon, "shop/p1", 0, 1, 0), (noon, "shop/p2", 0, 0, 1), (noon, "other/p1", 1, 0, 0),
            (noon - 9 * 86400, "shop/p1", 1, 0, 0)]
    (tmp_path / "watch" / "wakes.jsonl").write_text(
        "".join(json.dumps(dict(zip(("at", "me", "act", "kept", "shown"), r))) + "\n" for r in rows) + '{"at": 1')
    ts = [task("shop", 30), task("shop", 29), task("shop", 20), task("shop", 30, merged=False), task("shop", 30, review_of="x"), task("shop", 30, finished=None)]
    with mock.patch.object(pw.tasks, "all_tasks", return_value=ts):
        got = pw.count(tmp_path, noon - 3 * 86400, noon + 1)
        only = pw.count(tmp_path, noon - 3 * 86400, noon + 1, "other")
    assert got["shop"] == {"wakes": 2, "without": 2, "lines_kept": 1, "merged": 2, "wakes_per_merged": 1.0, "without_per_merged": 1.0}
    assert only == {"other": {"wakes": 1, "without": 1, "lines_kept": 0, "merged": 0, "wakes_per_merged": None, "without_per_merged": None}}
