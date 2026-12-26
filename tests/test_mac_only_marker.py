# -*- coding: utf-8 -*-
"""`mac_only("<the Mac part>")` (tests/mac_only.py): skips off macOS with the part as the reason, never on macOS."""
import subprocess
import sys
from pathlib import Path

import pytest

from mac_only import mac_branch, mac_only

TESTS = Path(__file__).resolve().parent
SAMPLE = '''
import sys
sys.path.insert(0, {tests!r})
sys.platform = {platform!r}
import unittest
from mac_only import mac_only

@mac_only("sandbox-exec")
def test_function(tmp_path):
    pass

class TestMethod(unittest.TestCase):
    @mac_only("osascript")
    def test_marked(self):
        pass
    def test_plain(self):
        pass

@mac_only("launchd")
class TestClass(unittest.TestCase):
    def test_one(self):
        pass
'''


def run(tmp_path, platform):
    """The sample file's report in a pytest of its own (no conftest of ours) on a pretended platform."""
    (tmp_path / "test_sample.py").write_text(SAMPLE.format(tests=str(TESTS), platform=platform))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "--rootdir", str(tmp_path),
                        "test_sample.py"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def test_linux_skips_with_the_mac_part_as_reason(tmp_path):
    out = run(tmp_path, "linux")
    assert "1 passed, 3 skipped" in out, out
    for part in ("sandbox-exec", "osascript", "launchd"):
        assert f"Mac only: {part}" in out, out


def test_macos_skips_nothing(tmp_path):
    out = run(tmp_path, "darwin")
    assert "4 passed" in out and "skipped" not in out, out


@pytest.mark.parametrize("part", ["", "  ", None, 3])
def test_a_reason_is_required(part):
    with pytest.raises(TypeError, match="Mac part"):
        mac_only(part)


def test_forgotten_reason_is_an_error_not_a_skip():
    with pytest.raises(TypeError, match="Mac part"):
        @mac_only
        def test_x():
            pass


def test_mac_branch_only_for_the_named_modules(monkeypatch):
    from ccbridge import orch_base, proctree, termguard
    from ccbridge.macos import keepawake
    monkeypatch.setattr(sys, "platform", "linux")
    with mac_branch(termguard):
        assert "macOS folder" in (termguard.path_refusal("/Library") or "")
        with pytest.raises(orch_base.OrchestratorError, match="Mac only"):       # not named: this is still Linux
            orch_base.refuse_mac_access(True)
        assert proctree._linux()
    assert "macOS" not in (termguard.path_refusal("/Library") or "")
    assert keepawake.proctree._linux()
