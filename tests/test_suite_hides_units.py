# -*- coding: utf-8 -*-
"""No test finds what is installed on this machine: the board's systemd unit, its LaunchAgent, the app's desktop files.
A pytest run with the suite's conftest starts from a made-up "real" user folder that holds all of them; neither its
tests nor their children find one (`hermetic_env.user_home`). Nothing real is read, installed or removed."""
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import hermetic_env  # noqa: E402

UNIT = Path(".config/systemd/user/ccbridge-board.service")
AGENT = Path("Library/LaunchAgents/com.vahpem.ccbridge.board.plist")

# prints every such file ccbridge finds, on any system
LOOK = """
from ccbridge import autostart_linux, cli_autostart, deskapp_install as d
desk = d.desktop_dir()
for p in (autostart_linux.unit_path(), cli_autostart.plist_path(), d.data_dir() / "applications" / d.NAME,
          desk / d.NAME if desk else None):
    if p and p.exists():
        print("FOUND", p)
print("looked")
"""


def install(home, data, desktop):
    from ccbridge import deskapp_install
    for p in (home / UNIT, home / AGENT, data / "applications" / deskapp_install.NAME, desktop / deskapp_install.NAME):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[Service]\nExecStart=/made/up serve\n")


def suite(tmp_path, body, home, **env):
    """A pytest run over `body` with the suite's conftest, started by a user whose folder is `home`. -> (rc, output)"""
    inner = tmp_path / "inner"
    inner.mkdir()
    (inner / "test_inner.py").write_text(textwrap.dedent(body))
    base = {k: v for k, v in os.environ.items() if k not in hermetic_env.USER_DIRS}
    path = [str(TESTS), str(TESTS.parent), str(Path(pytest.__file__).resolve().parents[1])]    # pytest: maybe a user site's
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest", "test_inner.py"],
                       cwd=str(inner), env=dict(base, HOME=str(home), PYTHONPATH=os.pathsep.join(path), **env),
                       capture_output=True, text=True, timeout=180)
    return p.returncode, p.stdout + p.stderr


def look(home, **env):
    base = {k: v for k, v in os.environ.items() if k not in hermetic_env.USER_DIRS}
    return subprocess.run([sys.executable, "-c", LOOK], cwd=str(TESTS.parent), env=dict(base, HOME=str(home), **env),
                          capture_output=True, text=True, timeout=60).stdout


LOOKS = f"""
    import subprocess, sys
    LOOK = {LOOK!r}
    def test_child():
        p = subprocess.run([sys.executable, "-c", LOOK], capture_output=True, text=True)
        assert p.stdout == "looked\\n", p.stdout + p.stderr
    def test_in_process(capsys):
        exec(LOOK, {{}})
        assert capsys.readouterr().out == "looked\\n"
"""


def test_suite_hides_units_agents_and_desktop_files(tmp_path):
    home = tmp_path / "user"
    install(home, home / ".local" / "share", home / "Desktop")
    assert look(home).count("FOUND") == 4                # they are there for anything that is not a test
    rc, out = suite(tmp_path, LOOKS, home)
    assert rc == 0 and "2 passed" in out, out


def test_suite_hides_units_when_the_desktop_folders_are_set_by_variables(tmp_path):
    home, data, desk = tmp_path / "user", tmp_path / "data", tmp_path / "desk"
    install(home, data, desk)
    env = {"XDG_DATA_HOME": str(data), "XDG_DESKTOP_DIR": str(desk), "XDG_CONFIG_HOME": str(home / ".config")}
    assert str(data) in look(home, **env)
    rc, out = suite(tmp_path, LOOKS, home, **env)
    assert rc == 0 and "2 passed" in out, out


def test_suite_hides_units_from_a_child_doctor(tmp_path):
    """The case that failed: `ccbridge doctor` as a child asked systemd about the installed unit, and the guard of
    `no_real_terminal` failed the test."""
    home = tmp_path / "user"
    install(home, home / ".local" / "share", home / "Desktop")
    rc, out = suite(tmp_path, """
        import os, shutil, subprocess, sys
        def test_doctor(tmp_path):
            p = subprocess.run([sys.executable, "-m", "ccbridge", "doctor"], capture_output=True, text=True,
                               env=dict(os.environ, CCBRIDGE_HOME=str(tmp_path / "cc"),
                                        CCBRIDGE_CLAUDE=shutil.which("true")))
            assert "Traceback" not in p.stderr and "autostart" in p.stdout, p.stdout + p.stderr
    """, home)
    assert rc == 0 and "1 passed" in out, out


def test_suite_hides_units_but_a_test_finds_its_own(tmp_path):
    """A test that sets HOME itself, as the autostart tests do, still finds the unit it puts there."""
    rc, out = suite(tmp_path, f"""
        import os, subprocess, sys
        LOOK = {LOOK!r}
        def test_own(tmp_path):
            unit = tmp_path / {str(UNIT)!r}
            unit.parent.mkdir(parents=True)
            unit.write_text("")
            p = subprocess.run([sys.executable, "-c", LOOK], capture_output=True, text=True,
                               env=dict(os.environ, HOME=str(tmp_path)))
            assert p.stdout == f"FOUND {{unit}}\\nlooked\\n", p.stdout + p.stderr
    """, tmp_path / "user")
    assert rc == 0 and "1 passed" in out, out


def test_suite_hides_units_links_no_folder_that_holds_them(tmp_path):
    """What the suite's HOME links from the real one (`hermetic_env.LINKED`) leads to none of those folders."""
    real, home = tmp_path / "real", tmp_path / "home"
    for name in hermetic_env.LINKED:
        (real / name).mkdir(parents=True)
    install(real, real / ".local" / "share", real / "Desktop")
    (real / ".gitconfig").write_text("[user]\n\tname = made up\n")
    home.mkdir()
    env = {"HOME": str(real), "XDG_DATA_HOME": str(real / "data"), "KEPT": "1"}
    hermetic_env.user_home(env, str(home))
    assert env == {"HOME": str(home), "KEPT": "1"}
    assert (home / ".gitconfig").read_text() == (real / ".gitconfig").read_text()
    assert all((home / name).is_dir() for name in hermetic_env.LINKED)
    found = [f for d, _, files in os.walk(home, followlinks=True) for f in files if f != ".gitconfig"]
    assert found == []
