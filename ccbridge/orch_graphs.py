# -*- coding: utf-8 -*-
"""`refresh-graphs`: write <run>/graph.json for runs that have none (older beacon only wrote it on a change), from
a COPY of the run's ledger: `ledger.db` (+ `-wal` / `-shm`) is copied into a temp dir, beacon's graph command runs
there exactly as `write_graph` runs it (`beacon graph --run <tmp> --no-open`, beacon's own python, never
imported), and the produced dict is written atomically to <run>/graph.json with its `dir` set to the real run dir.
beacon never opens the real ledger; nothing else in the run dir is touched; a failure is reported per run."""
import json
import os
import shutil
import subprocess
import tempfile

from . import config
from .orch_base import beacon_paths, refuse_inside_worker
from .runner import beacon_env

LEDGER = "ledger.db"
LEDGER_SIDE = ("-wal", "-shm")
GRAPH = "graph.json"
GRAPH_TIMEOUT = 120     # seconds per run, like write_graph


def run_dirs(root):
    """The run dirs under `root`, sorted by name (symlinks skipped: they may point anywhere)."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [os.path.join(root, n) for n in names
            if not os.path.islink(os.path.join(root, n)) and os.path.isdir(os.path.join(root, n))]


def graph_from_copy(bhome, bpy, run):
    """The graph dict beacon builds from a copy of `run`'s ledger, `dir` set to `run`. Raises RuntimeError."""
    with tempfile.TemporaryDirectory(prefix="ccbridge-graph-") as tmp:
        for suffix in ("",) + LEDGER_SIDE:
            src = os.path.join(run, LEDGER + suffix)
            if suffix and not os.path.isfile(src):
                continue
            shutil.copyfile(src, os.path.join(tmp, LEDGER + suffix))   # data only: the source is only read
        try:
            p = subprocess.run([bpy, "-m", "beacon", "graph", "--run", tmp, "--no-open"], capture_output=True,
                               text=True, env=beacon_env({"beacon_home": bhome}), stdin=subprocess.DEVNULL,
                               timeout=GRAPH_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"beacon graph took longer than {GRAPH_TIMEOUT} s")
        except OSError as e:
            raise RuntimeError(f"beacon graph could not run: {e}")
        if p.returncode != 0:
            raise RuntimeError(f"beacon graph exited {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}")
        try:
            with open(os.path.join(tmp, GRAPH), encoding="utf-8") as fh:
                g = json.load(fh)
        except FileNotFoundError:
            raise RuntimeError("beacon graph wrote no graph.json")
        except (OSError, ValueError) as e:
            raise RuntimeError(f"beacon graph wrote an unreadable graph.json: {e}")
    if not isinstance(g, dict):
        raise RuntimeError("beacon graph wrote a graph.json that is not an object")
    g["dir"] = run
    return g


def write_atomic(path, obj):
    """Write `obj` as JSON to `path` via a temp file beside it and os.replace; the temp file never stays."""
    tmp = f"{path}.tmp{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def refresh_graphs(cfg, all_runs=False):
    """-> [(run_dir, "made" | "skipped" | "failed", detail)] for every run dir under beacon_runs. Without
    `all_runs` a run that already has graph.json is skipped; a dir without a ledger is always skipped."""
    refuse_inside_worker()
    bhome, bpy = beacon_paths(cfg)
    out = []
    for run in run_dirs(os.path.realpath(config.expand(cfg["beacon_runs"]))):
        if not os.path.isfile(os.path.join(run, LEDGER)):
            out.append((run, "skipped", "no ledger"))
            continue
        if not all_runs and os.path.exists(os.path.join(run, GRAPH)):
            out.append((run, "skipped", "has graph.json"))
            continue
        try:
            g = graph_from_copy(bhome, bpy, run)
            write_atomic(os.path.join(run, GRAPH), g)
        except (RuntimeError, OSError) as e:
            out.append((run, "failed", str(e)))
            continue
        out.append((run, "made", GRAPH))
    return out
