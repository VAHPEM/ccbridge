# -*- coding: utf-8 -*-
"""The suite never reads the real `~/.mast/audit`: a standalone audit file there (a real Mast session wrote one) put
"(standalone)" into the Log tab index of tests that never made it. Here HOME stands for the real home."""
import os
import subprocess
import sys
from pathlib import Path

from ccbridge import logmast, logread

ROOT = str(Path(__file__).resolve().parent.parent)


def test_log_mast_standalone_hermetic(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setenv("HOME", str(tmp_path / "realhome"))
    audit = tmp_path / "realhome" / ".mast" / "audit"
    audit.mkdir(parents=True)
    (audit / "s.jsonl").write_text("{}\n")
    assert logmast.STANDALONE not in logmast.sources()
    assert logread.index()["streams"][1]["repos"] == []
    child = subprocess.run([sys.executable, "-c", "from ccbridge import logmast; print(list(logmast.sources()))"],
                           cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert (child.returncode, child.stdout.strip()) == (0, "[]"), child.stderr
    # without the override the product still reads ~/.mast/audit
    monkeypatch.delenv("CCBRIDGE_MAST_AUDIT")
    assert logmast.standalone_dir() == audit
    assert list(logmast.sources()) == [logmast.STANDALONE]
