"""config.load's loop over the three CCBRIDGE_* switches gives exactly what the base code's three `if`s gave."""
import json
import os

import pytest

from ccbridge import config

KEYS = ("CCBRIDGE_MAX_PARALLEL",)


def _base_load():
    """The base code's load(), verbatim (before the loop refactor)."""
    cfg = config._merge(dict(config.DEFAULTS), config._file())
    for var, key in config._ENV.items():
        if os.environ.get(var):
            cfg[key] = os.environ[var]
    if os.environ.get("CCBRIDGE_MAX_PARALLEL"):
        cfg["max_parallel"] = os.environ["CCBRIDGE_MAX_PARALLEL"]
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


VALUES = {"CCBRIDGE_MAX_PARALLEL": ["5", "0", "abc", ""]}


@pytest.mark.parametrize("var,val", [(k, v) for k, vs in VALUES.items() for v in vs] + [(None, None)])
def test_env_key_same_as_base(env, var, val):
    if var:
        env.setenv(var, val)
    assert _outcome(config.load) == _outcome(_base_load)


def test_env_keys_all_set_and_effective(env):
    for k, v in zip(KEYS, ("5",)):
        env.setenv(k, v)
    cfg = config.load()
    assert cfg == _base_load()
    assert cfg["max_parallel"] == 5


def test_env_keys_invalid_refused_like_base(env):
    env.setenv("CCBRIDGE_MAX_PARALLEL", "abc")
    assert _outcome(config.load)[0] == "exit" and _outcome(config.load) == _outcome(_base_load)


def test_config_keys_of_the_port_and_the_phone_are_read_and_ignored(env, tmp_path):
    """An old config.json or shell still has them: it loads as if they were not there, whatever their value."""
    (tmp_path / "home").mkdir()
    plain = config.load()
    for port, host in ((8765, "x.ts.net"), ("no number", 5), (None, None)):
        (tmp_path / "home" / "config.json").write_text(json.dumps({"graph_port": port, "remote_host": host}))
        env.setenv("CCBRIDGE_GRAPH_PORT", "9000")
        assert config.load() == plain
    assert not {"graph_port", "remote_host"} & set(config.DEFAULTS)


def test_removed_key_is_ignored_with_one_line(env, tmp_path, capsys):
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text('{"window": true, "keep_awake": false, "max_parallel": 4}', encoding="utf-8")
    env.setattr(config, "_TOLD", [])
    cfg = config.load()
    config.load()
    err = capsys.readouterr().err
    assert cfg["max_parallel"] == 4 and not {"window", "keep_awake"} & set(cfg)
    assert err.count("\n") == 1 and "ignored: keep_awake, window" in err
