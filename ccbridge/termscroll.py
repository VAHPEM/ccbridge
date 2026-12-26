# -*- coding: utf-8 -*-
"""How fast the mouse wheel scrolls a Claude or Eureka pane (config `pane_scroll_speed`, lines per notch).

Claude Code reads the environment variable VAR. Its command `/scroll-speed` saves the same variable under `env` in the
user's settings.json, which Claude Code's documentation puts above the process's own; ccbridge still leaves the variable
out while a value is saved there (`saved`), so the user's choice holds whichever of the two wins."""
import json
from pathlib import Path

VAR = "CLAUDE_CODE_SCROLL_SPEED"
MAX = 20                                # Claude Code cuts a higher value to this


def check_config(cfg):
    n = cfg["pane_scroll_speed"]
    if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 < n <= MAX:       # also refuses nan
        raise SystemExit(f"ccbridge: pane_scroll_speed must be a number of lines per wheel notch above 0, at most {MAX}")


def text(n):
    """The variable's value: 6 and 6.0 -> "6", 2.5 -> "2.5"."""
    return f"{n:g}"


def saved(claude_dir):
    """Did the user save a speed (`/scroll-speed`, or by hand) in `claude_dir`/settings.json? Unreadable: no."""
    try:
        d = json.loads((Path(claude_dir) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    env = d.get("env") if isinstance(d, dict) else None
    return isinstance(env, dict) and env.get(VAR) is not None


def screen(base, cfg, claude_dir):
    """`base` (`termlaunch.SCREEN`) with the configured speed, or without one where the user saved their own."""
    out = {k: v for k, v in base.items() if k != VAR}
    return out if saved(claude_dir) else {**out, VAR: text(cfg["pane_scroll_speed"])}
