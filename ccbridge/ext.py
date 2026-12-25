# -*- coding: utf-8 -*-
"""Plugins: the in-process hook interface between ccbridge's core and its two plugin packages.

`ccbridge_mast` (Mast: the gateway untrusted / lab work runs behind) and `ccbridge_tokaudit` (token audit) live
outside core. Each is loaded once per process from `<path>/ccbridge_<name>/__init__.py`, where `<path>` is the
config key `plugins.<name>` (`~` expanded like every other path key; empty or missing: the default, the plugin's own
repository `ccbridge-mast` / `ccbridge-tokaudit` beside the main checkout, else in home: `siblings`). The module, or the reason it could not be used, is cached.

Security: plugin code runs in the orchestrator's own process. Its path therefore comes from the config file only,
never from an environment variable a worker could set, and a path (configured or default) inside a task worktree
(`worktrees_dir`) is refused. (The default follows where this code lies, never the environment but HOME.)

Rules: an absent or broken plugin makes `call` return its `default`. Token audit never raises from `call`;
Mast's hook exceptions propagate (the caller decides), and `require_mast` FAILS CLOSED: untrusted or lab work
never starts without it.
"""
import importlib.util
import os
import sys
import threading

from . import config, siblings

API_VERSION = 1
NAMES = ("mast", "tokaudit")
HOOKS = {
    "mast": ("check", "held_by", "link_warning", "wire_task", "wire_bare", "direct_denied_warning", "strip_task",
             "strip_job", "cleanup", "accept_policy", "mark_job_text", "mark_task_text", "mark_result", "show",
             "repo_test_paragraph", "log_sources", "log_row", "log_parsed", "log_match", "log_text", "log_kept",
             "protect_targets"),
    "tokaudit": ("tick_step", "items", "followup_items", "board_info", "excluded", "all_states", "follow",
                 "add_parser"),
}

_LOCK = threading.RLock()
_CACHE = {}         # name -> (module or None, "" or why, absent: bool)


class MastRefused(Exception):
    """A refused start or read (usage, exit 2): nothing was created, nothing unmarked shown. Defined here, the base of
    `MastUnavailable`, so `untrusted` (which re-exports it) imports ext and ext never imports untrusted."""


class MastUnavailable(MastRefused):
    """Mast is required but its plugin is absent or broken: refused like any other `MastRefused`."""

    def __init__(self, reasons, why):
        self.reasons, self.why = reasons, why
        super().__init__(f"Mast is required ({reasons}) but the ccbridge-mast plugin is not available ({why}): "
                         "install or fix it, or pass --no-mast --why '<reason>' if the work is trusted.")


def _check_name(name):
    if name not in HOOKS:
        raise ValueError(f"unknown plugin {name!r} (known: {', '.join(NAMES)})")


def _under(child, parent):
    child, parent = os.path.realpath(child), os.path.realpath(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def validate_plugins(cfg):
    """config.validate's check of `plugins`: an object, mast / tokaudit -> a string; unknown keys ignored."""
    pl = cfg["plugins"]
    if not isinstance(pl, dict) or not all(isinstance(pl.get(k, ""), str) for k in NAMES):
        raise SystemExit("ccbridge: plugins must be an object: mast / tokaudit -> a path (a string)")


def plugin_dir(name, cfg=None):
    """(directory holding `ccbridge_<name>/`, configured: bool). From the config file's `plugins` key only; empty,
    missing or the default value: the default (`config.DEFAULTS["plugins"]`, the plugin's repository), not configured."""
    _check_name(name)
    cfg = config.load() if cfg is None else cfg
    plugins = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
    raw = plugins.get(name) or ""
    default = config.DEFAULTS["plugins"][name]
    found = siblings.locate(default)
    if not isinstance(raw, str) or raw.strip() in ("", default, found):     # found: config.load located it already
        return config.expand(found), False
    return config.expand(raw.strip()), True


def plugin_dirs(cfg=None):
    """[(name, directory)] of every plugin ext would load (configured or default). Never raises."""
    out = []
    for n in NAMES:
        try:
            out.append((n, str(plugin_dir(n, cfg)[0])))
        except (Exception, SystemExit):  # noqa: BLE001 - a bad config: that plugin is skipped
            pass
    return out


def _load(name):
    """(module or None, why, absent). Never raises."""
    pkg = "ccbridge_" + name
    try:
        cfg = config.load()
        base = plugin_dir(name, cfg)[0]
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a bad config is a broken plugin, never a crash here
        return None, f"cannot read the config: {e}", False
    pkg_dir = os.path.join(base, pkg)
    init = os.path.join(pkg_dir, "__init__.py")
    wt = config.expand(cfg.get("worktrees_dir") or config.DEFAULTS["worktrees_dir"])
    for p in (base, pkg_dir, init):       # configured or default: the code that runs, symlinks resolved
        if _under(p, wt):
            return None, f"{p} is inside the task worktrees ({wt}): never imported from there", False
    if not os.path.isfile(init):
        return None, f"absent: no {init}", True
    old = {k: v for k, v in sys.modules.items() if k == pkg or k.startswith(pkg + ".")}
    try:
        spec = importlib.util.spec_from_file_location(pkg, init, submodule_search_locations=[pkg_dir])
        if spec is None or spec.loader is None:
            return None, f"cannot import {init}", False
        mod = importlib.util.module_from_spec(spec)
        sys.modules[pkg] = mod            # relative imports inside the package need it
        spec.loader.exec_module(mod)
    except BaseException as e:  # noqa: BLE001 - SystemExit / KeyboardInterrupt from a plugin's import too
        _restore(pkg, old)
        if isinstance(e, KeyboardInterrupt):
            raise
        return None, f"import of {init} failed: {type(e).__name__}: {e}", False
    try:                                  # a module __getattr__ may raise anything: broken, never a crash
        version = getattr(mod, "API_VERSION", None)
        if type(version) is not int or version != API_VERSION:     # True / 1.0 are not 1
            _restore(pkg, old)
            return None, f"{pkg} API_VERSION is {version!r}, ccbridge needs {API_VERSION}", False
        missing = [h for h in HOOKS[name] if not callable(getattr(mod, h, None))]
    except BaseException as e:  # noqa: BLE001
        _restore(pkg, old)
        if isinstance(e, KeyboardInterrupt):
            raise
        return None, f"{pkg} attribute lookup failed: {type(e).__name__}: {e}", False
    if missing:
        _restore(pkg, old)
        return None, f"{pkg} lacks hook(s): {', '.join(missing)}", False
    return mod, "", False


def _restore(pkg, old):
    """Undo a failed load: its module and any submodule it imported leave sys.modules, the ones before come back
    (`old`: name -> module)."""
    for k in [k for k in sys.modules if k == pkg or k.startswith(pkg + ".")]:
        sys.modules.pop(k, None)
    sys.modules.update(old)


def _get(name):
    _check_name(name)
    with _LOCK:                           # one load per process, even when two threads ask at once
        if name not in _CACHE:
            _CACHE[name] = _load(name)
        return _CACHE[name]


def reset():
    """Forget the cache (tests; a later `ccbridge` process loads afresh anyway)."""
    with _LOCK:
        _CACHE.clear()


def mast():
    """The Mast plugin module, or None when it is absent or broken."""
    return _get("mast")[0]


def tokaudit():
    """The token-audit plugin module, or None when it is absent or broken."""
    return _get("tokaudit")[0]


def status(name):
    """(ok, why): why is "" when ok, else names the reason (absent: the path; broken: what failed)."""
    mod, why, _absent = _get(name)
    return mod is not None, why


def absent(name):
    """True when the plugin is simply not installed (as opposed to broken)."""
    return _get(name)[2]


def call(name, hook, *a, default=None, **kw):
    """Call `hook` of plugin `name`; an absent or broken plugin returns `default`. Token audit never raises
    (its hook's exception returns `default`); a Mast hook's exception propagates."""
    if name == "tokaudit":
        try:
            mod = _get(name)[0]
            return default if mod is None or hook not in HOOKS[name] else getattr(mod, hook)(*a, **kw)
        except (Exception, SystemExit):  # noqa: BLE001 - token audit must never break core
            return default
    _check_name(name)
    if hook not in HOOKS[name]:
        raise ValueError(f"{name} has no hook {hook!r}")
    mod = _get(name)[0]
    return default if mod is None else getattr(mod, hook)(*a, **kw)


def require_mast(reasons):
    """The Mast module, or MastUnavailable: FAIL CLOSED, untrusted or lab work never starts without Mast."""
    if not isinstance(reasons, str):
        reasons = ", ".join(str(r) for r in reasons)
    mod, why, _absent = _get("mast")
    if mod is None:
        raise MastUnavailable(reasons or "untrusted work", why)
    return mod


def _own_row(mod):
    """(level, detail) of a loaded plugin's optional `doctor_row()`; none: ("OK", ""). An exception or any other shape
    than (OK | WARN | FAIL, text or None) is a WARN saying so: doctor never crashes on a plugin."""
    try:
        fn = getattr(mod, "doctor_row", None)
        if fn is None:
            return "OK", ""
        got = fn()
        if (isinstance(got, (tuple, list)) and len(got) == 2 and got[0] in ("OK", "WARN", "FAIL")
                and (got[1] is None or isinstance(got[1], str))):
            return got[0], " ".join((got[1] or "").split())        # one row, one line
        return "WARN", "its doctor_row() did not return (OK, WARN or FAIL, text)"
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001 - SystemExit from a plugin too
        return "WARN", f"its doctor_row() failed: {type(e).__name__}"


def doctor_rows(row):
    """doctor: Mast FAIL when absent or broken (with why); token audit INFO. A loaded plugin: OK, or what its own
    `doctor_row()` reports. Each row names the directory it loads from."""
    from . import proctree
    for name, what, bad in (("mast", "mast plugin", "FAIL"), ("tokaudit", "token audit plugin", "INFO")):
        mod, why, gone = _get(name)
        if mod is not None:               # the directory actually loaded: the one holding the package
            where = "from " + os.path.dirname(os.path.dirname(os.path.abspath(mod.__file__)))
            level, said = _own_row(mod)
            row(level, what, (f"{where}: {said}" if said else where) if level == "OK"
                else f"{said} ({where})" if said else where)
            continue
        try:
            where = plugin_dir(name)[0]
        except (Exception, SystemExit):  # noqa: BLE001 - a bad config is already named by `why`
            where = "?"
        if gone and proctree._linux():    # a new machine: the command, not only the folder it looked in
            why += f": git clone https://github.com/VAHPEM/ccbridge-{name}.git {where}"
        row(bad, what, f"{why} (from {where})")
