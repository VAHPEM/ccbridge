# -*- coding: utf-8 -*-
"""Tests only: where the core suite takes its plugins from. ccbridge's own code reads plugin dirs from the config file
only (`ext.plugin_dir`); the tests load them from the plugin checkouts: env `CCBRIDGE_MAST_SRC` / `CCBRIDGE_TOKAUDIT_SRC`
(default: beside the main checkout, else the REAL home's `~/ccbridge-<name>`), resolved ONCE by `tests/conftest.py` at import,
before the scrub of every `CCBRIDGE_*` variable and before any test changes HOME.

`setup()` patches this process's `ccbridge.ext` and writes a user site (PYTHONUSERBASE) whose `usercustomize`
(`tests/childshim/`) patches it in every child the tests start. A missing checkout: `MISSING` names it in ONE line."""
import importlib.util
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VARS = {"mast": "CCBRIDGE_MAST_SRC", "tokaudit": "CCBRIDGE_TOKAUDIT_SRC"}
DEFAULTS = {"mast": "~/ccbridge-mast", "tokaudit": "~/ccbridge-tokaudit"}
PATHS = {}      # name -> the checkout (absolute, symlinks resolved)
MISSING = {}    # name -> the one line naming the checkout and its variable
SHIM = os.path.join(HERE, "childshim", "usercustomize.py")
PY_VERSIONS = ("", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14")   # framework builds use lib/python/site-packages


def real_siblings():
    """ccbridge/siblings.py as a module of its own: the shim's patch of `ccbridge.siblings` never reaches it."""
    spec = importlib.util.spec_from_file_location("ccbridge_tests_siblings",
                                                  os.path.join(os.path.dirname(HERE), "ccbridge", "siblings.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def resolve(environ=None):
    environ = os.environ if environ is None else environ
    locate = real_siblings().locate
    for name, var in VARS.items():
        path = os.path.realpath(os.path.expanduser(environ.get(var) or locate(DEFAULTS[name])))
        PATHS[name] = path
        if os.path.isfile(os.path.join(path, "ccbridge_" + name, "__init__.py")):
            MISSING.pop(name, None)
        else:
            MISSING[name] = (f"ccbridge tests: no ccbridge-{name} plugin checkout at {path} "
                             f"(set {var} to a ccbridge-{name} checkout)")
    return dict(PATHS)


def shim_module():
    """tests/childshim/usercustomize.py as a module of this process (its `install` / `patch`)."""
    mod = sys.modules.get("ccbridge_tests_childshim")
    if mod is None:
        spec = importlib.util.spec_from_file_location("ccbridge_tests_childshim", SHIM)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    return mod


def write_user_site(base):
    """A user site under `base` holding the child shim and the resolved paths -> `base` (the PYTHONUSERBASE)."""
    for v in PY_VERSIONS:
        d = os.path.join(base, "lib", "python" + v, "site-packages")
        os.makedirs(d, exist_ok=True)
        shutil.copyfile(SHIM, os.path.join(d, "usercustomize.py"))
        with open(os.path.join(d, "plugin_paths.json"), "w", encoding="utf-8") as fh:
            json.dump(PATHS, fh)
    return base


def setup(environ, user_base):
    """This process and its children load the plugins from the checkouts (`environ`: os.environ, gets PYTHONUSERBASE)."""
    shim_module().install(PATHS)
    environ["PYTHONUSERBASE"] = write_user_site(user_base)


def mast(sub=None):
    """The loaded Mast plugin (`ext.mast()`), or its submodule `sub` (`ccbridge_mast.<sub>`): what tests import and
    patch now that the `ccbridge/<module>.py` shims are gone. Not loadable: an error naming why in one line."""
    from ccbridge import ext
    mod = ext.mast()
    if mod is None:
        raise RuntimeError(MISSING.get("mast") or f"ccbridge tests: the Mast plugin is not loadable: {ext.status('mast')[1]}")
    return importlib.import_module("ccbridge_mast." + sub) if sub else mod
