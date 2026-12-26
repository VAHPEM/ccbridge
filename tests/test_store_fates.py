# -*- coding: utf-8 -*-
"""`store_fates`: the design's inventory (docs/design/STORE.md 1.1-1.6) and the import's table say the same of every file."""
import re

import pytest

import test_store_inventory as inv
from ccbridge import store_fates

ELSEWHERE = ("<run>", "<frozen", "~/", "<data>", "/srv", "/backup", "/run", "<Trash>", "<repo>/")      # rows of 1.7: outside the home


def samples():
    """[(a path below the home, its fate in the design)]: every placeholder filled in."""
    out = []
    for r in inv.rows():
        for cell in re.findall(r"`([^`]+)`", r[0]):
            if r[0].lstrip("`").startswith(ELSEWHERE):
                continue
            cell = cell.replace("H/", "").replace("<date>", "2026-12-24").replace("<day>", "2026-12-24")
            cell = cell.replace("<pause or stopall>-<private or wait><-person>", "pause-wait-ve")
            if cell == "step.lock":
                cell = "tasks/<id>/" + cell
            if cell.startswith(("<batch>", "run-<n>")):
                cell = ("mergeq/r/runs/" if "batch" in cell else "vlint/r/") + cell
            want = "dropped" if cell == "repos.json.lock" else r[6].split(" ")[0].rstrip(":,")      # its row says so at the end
            out.append((re.sub(r"<[^>]+>", "7", cell).replace("*", "anything.x"), want))
    return out


def test_every_row_of_the_design_has_the_same_fate_here():
    got = samples()
    assert len(got) > 150
    wrong = [(p, want, store_fates.fate(p)) for p, want in got
             if (store_fates.fate(p) or ("none",))[0] != ("own" if p.startswith(("store/freeze", "before-store", "replaced")) else want)]
    assert not wrong, wrong


def test_every_row_here_is_in_the_design():
    paths = [p for p, _ in samples()]
    unused = [rx.pattern for f, k, rx in store_fates.TABLE if not any(rx.fullmatch(p) for p in paths) and k != "other"]
    assert not unused, unused


@pytest.mark.parametrize("path", ["brand-new.json", "orch/new.json", "eureka/x.json", "logs/x/2026-1-1.jsonl", "mergeq/r/x", "tasks/t1"])
def test_a_name_without_a_row(path):
    assert store_fates.fate(path) is None


@pytest.mark.parametrize("path, want", [
    ("tasks/t1/task.json.tmp123", ("dropped", "-")), ("jobs/j/meta.json.tmp9", ("dropped", "-")), ("jobs/j/pic.tmp9", ("file", "other")),
    ("jobs/j/sub/meta.json", ("file", "other")), ("tasks/t/out/task.json", ("file", "other")),
    ("tasks/t/task.json.tmp3", ("dropped", "-")), ("store/freeze.tmp12", ("own", "-")), ("api_share.lock", ("file", "-")), ("api_rest.json", ("file", "-")),
    ("ccbridge-anthropic-api.cred.77.tmp", ("dropped", "-")), ("eureka_billing.json.77.tmp", ("dropped", "-")), ("jobs/j/pic.7.tmp", ("file", "other")),
    ("machine-id." + "a" * 32, ("dropped", "-"))])
def test_atomic_writes_and_exact_names(path, want):
    assert store_fates.fate(path) == want


def test_the_first_part_of_every_row_is_known():
    assert all(store_fates.top(p.split("/")[0]) for p, _ in samples())
    assert all(map(store_fates.top, ("tasks", "store", "before-store-2026-12-24", "replaced-x", "app", "testsock-1-2-x", "api-1-2-x", "lab-quarantine",
                                         "config.json")))
    assert not any(map(store_fates.top, ("api-notes", "task","tasks2", "my-notes", "x", "", "json", "before-store")))
