# -*- coding: utf-8 -*-
"""The repositories that lie beside ccbridge's MAIN checkout (labhand, mast, agent-usage-coach, the two plugins).

A default path such as `~/labhand` (`REPOS`, config.DEFAULTS) means: the folder of that name beside the main checkout
when it exists, else the one in home. Only the default's own text is looked up (`ccbridge config` writes every default
into config.json, so that text there is no choice of the user's); any other value stays as it is.

A task worktree is not the main checkout: its `.git` file names its git folder, whose `commondir` names the common
one, `<main checkout>/.git`. Those two small files are read once per process; git itself is never started. Nothing
here comes from the environment but HOME."""
import functools
import os
import shlex

REPOS = ("ccbridge-mast", "ccbridge-tokaudit", "labhand", "mast", "agent-usage-coach")
KEYS = ("frozen_source", "coach_root", "mast_policy")       # config keys whose default is a path in one of REPOS
_ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))


def _line(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as fh:
        return fh.read().strip()


@functools.lru_cache(maxsize=None)
def _main(root):
    dot = os.path.join(root, ".git")
    if not os.path.isfile(dot):
        return root                     # the main checkout itself, or a copy without git
    try:
        text = _line(dot)
        if not text.startswith("gitdir:"):
            return None
        gitdir = os.path.join(root, text[len("gitdir:"):].strip())
        if not os.path.exists(os.path.join(gitdir, "commondir")):
            return root if os.path.isdir(gitdir) else None      # a submodule or --separate-git-dir: no worktree
        common = os.path.realpath(os.path.join(gitdir, _line(gitdir, "commondir")))
    except (OSError, ValueError):
        return None
    return os.path.dirname(common) if os.path.basename(common) == ".git" else None


def main_checkout(root=None):
    """The main checkout of the ccbridge checkout at `root` (default: the one this file is in), None when unknown."""
    return _main(os.path.realpath(root) if root else _ROOT)


def locate(path):
    """`path`, but a default `~/<one of REPOS>[/...]` -> that path beside the main checkout when the folder exists."""
    if not isinstance(path, str) or not path.strip().startswith("~/"):
        return path
    name, _, rest = path.strip()[2:].partition("/")
    main = main_checkout() if name in REPOS else None
    folder = os.path.join(os.path.dirname(main), name) if main else ""
    if not folder or not os.path.isdir(folder):
        return path
    return os.path.join(folder, rest) if rest else folder


def apply(cfg, defaults):
    """`cfg` (changed in place) with every value that is still the default's text located; `defaults`: config.DEFAULTS."""
    for k in KEYS:
        if cfg.get(k) == defaults[k]:
            cfg[k] = locate(cfg[k])
    if isinstance(cfg.get("plugins"), dict):
        cfg["plugins"] = {n: locate(p) if p == defaults["plugins"].get(n) else p for n, p in cfg["plugins"].items()}
    return cfg


def launcher():
    """The main checkout's `bin/ccbridge` as a command to show Ve: quoted for a shell, home as `~`."""
    main = main_checkout()
    exe = os.path.join(main, "bin", "ccbridge") if main else ""
    if not os.path.isfile(exe):
        return "~/ccbridge/bin/ccbridge"
    home = os.path.realpath(os.path.expanduser("~")).rstrip("/")
    return "~/" + shlex.quote(exe[len(home) + 1:]) if home and exe.startswith(home + "/") else shlex.quote(exe)
