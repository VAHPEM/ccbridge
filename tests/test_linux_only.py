# -*- coding: utf-8 -*-
"""ccbridge runs on Linux only: nothing Mac-only comes back into the tree, a removed option is unknown, a removed config key
is ignored with the line for unknown keys, and a task or job written by a Mac's ccbridge is still read."""
import ast
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import ResBase  # noqa: E402

from ccbridge import config, factory_move, jobs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORD = re.compile(r"macos|darwin|osascript|applescript|launchd|launchctl|Terminal\.app", re.I)
# what may name the Mac, and why
ALLOWED = {
    "docs/LESSONS.md": "history", "docs/ARCHITECTURE.md": "two dated measurements",
    "docs/MAP.md": "client/, which runs on Windows, macOS and Linux",
    "ccbridge/store_export.py": "the import of an old home", "ccbridge/store_load_more.py": "the import of an old home",
    "tests/store_home.py": "such an old home", "tests/test_store_import_trip.py": "such an old home",
    "tests/test_rule_texts.py": "the words no rule text may hold", "tests/test_linux_only.py": "this test",
    "deploy/scan/betterleaks.json": "the checksums of another project's downloads",
}
ALLOWED_UNDER = ("docs/design/", "client/", "ccbridge/web/vendor/", "tests/tools/model_bakeoff/")      # dated or foreign
SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", ".pytest_cache"}
# options, holds, variables, keys, functions and job files that went with the Mac: only tests of old homes and config.GONE may hold them
REMOVED = re.compile(r"allow.mac|mac.desktop|labhand.mac|CCBRIDGE_NO_(?:WINDOW|NOTIFY)|keep_awake|hold_health_vm|stop_all_vms|utmctl"
                     r"|window_script|_window close|view\.command|(?-i:\b(?:VM_HOLDS|USER_FOLDERS|SYSTEM_FOLDERS)\b)", re.I)
PLATFORM = re.compile(r"sys\.platform|platform\.system\(|\.sysname\b")
MAC_FIELDS = {"allow_mac": True, "holds": ["mac-desktop"], "window": "w1", "keep_awake": True, "caffeinate_pid": 999999}


def files():
    for d, subs, names in os.walk(ROOT):
        subs[:] = [s for s in subs if s not in SKIP_DIRS]
        for n in names:
            p = Path(d, n)
            if n != ".git" and not n.endswith(("-bak", ".pyc")) and p.is_file():
                yield p.relative_to(ROOT).as_posix(), p


def test_linux_only_no_mac_folder():
    assert [d for d in ("ccbridge", "tests", "docs") if (ROOT / d / "macos").exists()] == []


def test_linux_only_no_file_names_the_mac():
    bad = [f for f, p in files() if f not in ALLOWED and not f.startswith(ALLOWED_UNDER)
           and WORD.search(p.read_text(encoding="utf-8", errors="replace"))]
    assert bad == [], "say what holds on Linux, or name the file in ALLOWED with its reason"


def test_linux_only_no_text_or_code_names_a_removed_option():
    bad = [f for f, p in files() if f not in ("ccbridge/config.py", "docs/LESSONS.md") and not f.startswith(ALLOWED_UNDER)
           and (not f.startswith("tests/") or f.startswith(("tests/vm/", "tests/tools/")))
           and REMOVED.search(p.read_text(encoding="utf-8", errors="replace"))]
    assert bad == []


def test_linux_only_the_map_names_only_test_files_that_exist():
    """A worker runs what the map names. A plugin's own test is written "ccbridge-mast's `tests/...`"."""
    here = {p.name for p in (ROOT / "tests").rglob("test_*.py")}
    texts = [ROOT / "docs/MAP.md", *sorted((ROOT / "docs/map").glob("*.md"))]
    named = [(p.name, n) for p in texts
             for n in re.findall(r"(?<!ccbridge-mast's `tests/)\b(test_\w+\.py)", p.read_text(encoding="utf-8"))]
    assert len(named) > 100 and [x for x in named if x[1] not in here] == []


def test_linux_only_the_trial_machine_sets_only_known_keys():
    """`ccbridge config KEY=VALUE` refuses an unknown key, and the machine's setup would end there."""
    tree = ast.parse((ROOT / "tests/vm/guest/setup.py").read_text(encoding="utf-8"))
    f = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "settings")
    keys = [k.value for n in ast.walk(f) if isinstance(n, ast.Dict) for k in n.keys if isinstance(k, ast.Constant)]
    assert "person" in keys and sorted(set(keys) - set(config.DEFAULTS)) == []


def test_linux_only_every_exception_is_still_needed():
    assert [f for f in ALLOWED if not WORD.search((ROOT / f).read_text(encoding="utf-8"))] == []


def test_linux_only_the_code_asks_no_platform():
    bad = [p.name for p in sorted((ROOT / "ccbridge").glob("*.py")) if PLATFORM.search(p.read_text(encoding="utf-8"))]
    assert bad == []


def test_linux_only_the_settings_factory_move_writes_hold_no_removed_key():
    """Each key it sets or takes over is one that ccbridge still reads."""
    written = {*factory_move.FIXED, *factory_move.SHARED, *factory_move.FOR_ALL}
    assert sorted(written & set(config.GONE)) == []
    assert sorted(written - set(config.DEFAULTS)) == []


class TestOldHome(ResBase):
    def test_linux_only_the_option_is_unknown(self):
        t, p = self.task("--allow-mac", check=False)
        self.assertEqual((t, p.returncode), (None, 2))
        self.assertIn("unrecognized arguments: --allow-mac", p.stderr)

    def test_linux_only_a_removed_key_is_ignored_with_one_line(self):
        f = self.home / "config.json"
        d = json.loads(f.read_text()) if f.exists() else {}
        f.write_text(json.dumps(dict(d, keep_awake=True, window="terminal", utmctl="/x")))
        p = self.cc("board")
        said = [ln for ln in p.stderr.splitlines() if "unknown key" in ln]
        self.assertEqual(len(said), 1, p.stderr)
        self.assertTrue(said[0].endswith("ignored: keep_awake, utmctl, window"), said)

    def test_linux_only_an_old_task_and_job_are_read_everywhere(self):
        t, _ = self.task()
        self.wait_job(t)
        j = jobs.all_jobs()[0]
        for f in (Path(t.dir) / "task.json", Path(j.dir) / "meta.json"):
            f.write_text(json.dumps(dict(json.loads(f.read_text()), **MAC_FIELDS)))
        self.assertIn(t.id, self.cc("task", "show", t.id).stdout)
        self.assertIn(t.id, self.cc("board").stdout)
        self.cc("tick")
        self.assertEqual(self.cc("status", j.id).returncode, 0)
        self.cc("task", "finish", t.id, "--no-commit", "--force")
        d = json.loads((Path(t.dir) / "task.json").read_text())
        self.assertEqual((d["status"], d["allow_mac"]), ("done", True))
