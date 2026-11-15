# -*- coding: utf-8 -*-
"""Settings: defaults, ~/.ccbridge/config.json, then CCBRIDGE_* environment overrides."""
import json
import os
from pathlib import Path

DEFAULTS = {
    "permission_mode": "auto",          # how Claude Code starts; "auto" = its classifier reviews each action
    "model": "",                        # "" = Claude Code's default model
    "window": True,                     # open a Terminal window that follows the job
    "notify": True,                     # macOS notification when a job ends
    "claude": "",                       # "" = `claude` on PATH, else ~/.local/bin/claude
    "beacon_home": "~/beacon-frozen",   # directory containing the beacon package to run
    "beacon_python": "~/beacon-frozen/py",  # python (with `mcp`) for beacon's CLI, hooks and MCP server
    "beacon_runs": "~/beacon-runs",     # where `ccbridge beacon` creates runs by default
}

PERMISSION_MODES = ("default", "acceptEdits", "plan", "auto", "dontAsk", "bypassPermissions")

_ENV = {
    "CCBRIDGE_CLAUDE": "claude",
    "CCBRIDGE_PERMISSION_MODE": "permission_mode",
    "CCBRIDGE_MODEL": "model",
    "CCBRIDGE_BEACON_HOME": "beacon_home",
    "CCBRIDGE_BEACON_PYTHON": "beacon_python",
    "CCBRIDGE_BEACON_RUNS": "beacon_runs",
}


def home() -> Path:
    return Path(os.environ.get("CCBRIDGE_HOME") or "~/.ccbridge").expanduser()


def jobs_dir() -> Path:
    return home() / "jobs"


def repo_root() -> Path:
    """The checkout this package runs from (the directory that contains `ccbridge/`)."""
    return Path(__file__).resolve().parent.parent


def expand(p):
    return os.path.abspath(os.path.expanduser(p)) if p else p


def load() -> dict:
    cfg = dict(DEFAULTS)
    path = home() / "config.json"
    try:
        with open(path, encoding="utf-8") as fh:
            user = json.load(fh)
    except FileNotFoundError:
        user = {}
    except (OSError, ValueError) as e:
        raise SystemExit(f"ccbridge: cannot read {path}: {e}")
    if not isinstance(user, dict):
        raise SystemExit(f"ccbridge: {path} must hold a JSON object")
    unknown = sorted(set(user) - set(DEFAULTS))
    if unknown:
        raise SystemExit(f"ccbridge: unknown key(s) in {path}: {', '.join(unknown)}")
    cfg.update(user)
    for var, key in _ENV.items():
        if os.environ.get(var):
            cfg[key] = os.environ[var]
    if os.environ.get("CCBRIDGE_NO_WINDOW"):
        cfg["window"] = False
    if os.environ.get("CCBRIDGE_NO_NOTIFY"):
        cfg["notify"] = False
    if cfg["permission_mode"] and cfg["permission_mode"] not in PERMISSION_MODES:
        raise SystemExit(f"ccbridge: permission_mode must be one of {', '.join(PERMISSION_MODES)}")
    return cfg
