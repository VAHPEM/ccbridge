# -*- coding: utf-8 -*-
"""tests/tools/store_bench.py --quick: the measuring script of docs/design/STORE.md works, and what it proves at small scale holds
(isolation, spool, no lost row). Its times are not judged here: a busy machine would decide. Skipped without a PostgreSQL 18."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "tests", "tools", "store_bench.py")


@pytest.fixture(scope="module")
def quick(tmp_path_factory):
    d = tmp_path_factory.mktemp("bench")
    out = d / "quick.json"
    r = subprocess.run([sys.executable, BENCH, "--quick", "--json", str(out), "--dir", str(d)], capture_output=True, text=True,
                       timeout=180)
    if r.returncode == 2:
        pytest.skip(r.stderr.strip()[-200:])
    assert out.exists(), r.stderr[-2000:]
    return dict(json.loads(out.read_text(encoding="utf-8")), left=[p.name for p in d.iterdir()])


def test_store_bench_quick_runs_every_part(quick):
    assert set(quick["parts"]) == {"load", "call", "clients", "server", "isolation", "testdb"}
    load = quick["parts"]["load"]
    assert load["writes"] > 0 and load["errors"] == 0 and load["rows_equal_acknowledged"] and load["p99_ms"] > 0
    assert quick["parts"]["testdb"]["databases"] == 10


def test_store_bench_quick_loses_no_row(quick):
    c, s = quick["parts"]["clients"], quick["parts"]["server"]
    assert c["kills"] == 12 and c["acknowledged"] >= 12 and c["lost"] == 0 and c["halves"] == 0
    assert s["server_kills"] == 1 and s["acknowledged"] > 0 and s["lost"] == 0 and s["twice"] == 0
    assert s["job_ends_arrived"] == s["job_ends_spooled"] == 5 and s["forged_refused"]


def test_store_bench_quick_isolation(quick):
    p = quick["parts"]["isolation"]
    assert p["fails"] == []
    for name in ("a product opens factory", "a product opens another product", "factory opens a product",
                 "superuser from outside the server", "factory rewrites an event", "factory_read reads a job's signing key"):
        assert p[name].startswith("refused"), name
    box = p["sandbox"]
    if "skipped" in box:
        pytest.skip(box["skipped"])
    sys.path.insert(0, os.path.dirname(BENCH))
    try:
        import store_bench
    finally:
        sys.path.remove(os.path.dirname(BENCH))
    held = store_bench.box_holds(box)
    assert len(held) == 9 and all(held.values()), (held, box)


def test_store_bench_quick_leaves_nothing(quick):
    assert quick["left"] == ["quick.json"]


def test_store_bench_quick_says_when_it_cannot_run(tmp_path):
    env = dict(os.environ, PATH=str(tmp_path), CCB_BENCH_UV="1", CCBRIDGE_PG_BIN="")
    r = subprocess.run([sys.executable, BENCH, "--quick", "--server", "docker"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "store_bench: no" in r.stderr
