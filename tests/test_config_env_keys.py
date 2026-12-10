"""config.load's loop over the four CCBRIDGE_* switches gives exactly what the base code's four `if`s gave."""
import os

import pytest

from ccbridge import config

KEYS = ("CCBRIDGE_NO_WINDOW", "CCBRIDGE_NO_NOTIFY", "CCBRIDGE_MAX_PARALLEL", "CCBRIDGE_GRAPH_PORT")


def _base_load():
    """The base code's load(), verbatim (before the loop refactor)."""
    cfg = config._merge(dict(config.DEFAULTS), config._file())
    for var, key in config._ENV.items():
        if os.environ.get(var):
            cfg[key] = os.environ[var]
    if os.environ.get("CCBRIDGE_NO_WINDOW"):
        cfg["window"] = False
    if os.environ.get("CCBRIDGE_NO_NOTIFY"):
        cfg["notify"] = False
    if os.environ.get("CCBRIDGE_MAX_PARALLEL"):
        cfg["max_parallel"] = os.environ["CCBRIDGE_MAX_PARALLEL"]
    if os.environ.get("CCBRIDGE_GRAPH_PORT"):
        cfg["graph_port"] = os.environ["CCBRIDGE_GRAPH_PORT"]
    return config.validate(cfg)


def _outcome(fn):
    try:
        return ("ok", fn())
    except SystemExit as e:
        return ("exit", str(e))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


VALUES = {"CCBRIDGE_NO_WINDOW": ["1", "0", "no", ""], "CCBRIDGE_NO_NOTIFY": ["1", "0", "no", ""],
          "CCBRIDGE_MAX_PARALLEL": ["5", "0", "abc", ""], "CCBRIDGE_GRAPH_PORT": ["9000", "x", "-1", ""]}


@pytest.mark.parametrize("var,val", [(k, v) for k, vs in VALUES.items() for v in vs] + [(None, None)])
def test_env_key_same_as_base(env, var, val):
    if var:
        env.setenv(var, val)
    assert _outcome(config.load) == _outcome(_base_load)


def test_env_keys_all_set_and_effective(env):
    for k, v in zip(KEYS, ("1", "1", "5", "9100")):
        env.setenv(k, v)
    cfg = config.load()
    assert cfg == _base_load()
    assert (cfg["window"], cfg["notify"], cfg["max_parallel"], cfg["graph_port"]) == (False, False, 5, 9100)


def test_env_keys_invalid_refused_like_base(env):
    env.setenv("CCBRIDGE_MAX_PARALLEL", "abc")
    assert _outcome(config.load)[0] == "exit" and _outcome(config.load) == _outcome(_base_load)
