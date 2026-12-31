# -*- coding: utf-8 -*-
"""The files that guard the approval need the owner's yes, whatever the setting says; and the choice of reviews does not hear of them."""
import ast
import os
import re
from pathlib import Path

import pytest

from ccbridge import approval_paths, approvals, config, merge_rule, review_need, tasks
from test_approvals_queue import Base, RISK, git

ROOT = Path(__file__).resolve().parent.parent
NAMED = [f"ccbridge/{x}.py" for x in (
    "approval_paths", "approvals", "webapproval", "store_approvals", "cli_approval", "store_door", "store_door_rights", "store_door_client", "store_door_worker",
    "store_door_list", "store_door_switch", "store_door_runner", "store_schema", "store_schema_approvals", "store_schema_door", "store_people", "store", "corehome",
    "config", "boardsock", "boardvouch", "accounts", "review_need", "orch_ident", "orch_person", "repoid", "webask", "webpeople", "factory_core",
    "factory_update", "person_runner", "mergeq", "mergeq_bare", "mergeq_run", "mergeq_take", "merge_gate", "merge_rule", "orch_finish", "worktree",
    "procenv", "bootinfo", "term_server", "term_start", "boardforward", "deskapp", "deskapp_win", "deskapp_scheme", "deskapp_panes",
    "deskapp_route", "termws", "termlaunch", "cli_account", "orchestrator", "people_act", "store_paused", "boardserver", "__init__", "__main__")] + [
    "ccbridge/web/approvals.js", "ccbridge/web/index.html", "ccbridge/web/vendor/xterm/xterm.js", "deploy/factory/switch.sh", "deploy/factory/ccb-helper.py", "deploy/factory/ccb-backup.py", "deploy/postgres/pg_hba.conf",
    "deploy/postgres/barman/drill.sh", "deploy/products/admin.sh", "bin/ccbridge", "tests/test_approvals_guard.py"]


def guarded(path):
    return any(review_need.glob_re(g).match(path) for g in approval_paths.GUARDS) or bool(approval_paths.ROOT_NAME.match(path))


@pytest.mark.parametrize("path", NAMED)
def test_approvals_guard_names_each_file(path):
    assert (ROOT / path).is_file(), "it has another name now: put the new one into the list"
    assert guarded(path)


def test_approvals_guard_no_entry_is_left_over_and_not_all_is_guarded():
    assert [g for g in approval_paths.FILES if not any(ROOT.glob(g))] == []
    assert not any(guarded(p) for p in ("ccbridge/jobs.py", "ccbridge/web/board.css", "ccbridge/web/map.json", "docs/MAP.md", "README.md", "src/config.py"))


@pytest.mark.parametrize("path", [
    "ccbridge/approvals/__init__.py", "ccbridge/approvals/x.py", "ccbridge/store_door_rights/__init__.py", "ccbridge/config.cpython-313-x86_64-linux-gnu.so",
    "ccbridge/config.abi3.so", "ccbridge/config.pyc", "ccbridge/approvals", "ccbridge/__pycache__/approvals.cpython-313.pyc", "ccbridge/__init__.py",
    "ccbridge/__init__.abi3.so", "ccbridge/__main__.py", "contextlib.py", "sitecustomize.py", "json/__init__.py", "json/__init__.abi3.so", "json.abi3.so",
    "contextlib.pyc", "__pycache__/json.cpython-313.pyc", "contextlib"])
def test_approvals_guard_files_that_shadow_a_guard(path):
    """What Python loads instead of a guarded module, or before it: added files, so no entry for the module itself names them."""
    assert guarded(path)


def test_approvals_guard_each_module_has_its_shadows():
    mods = [g[:-3] for g in approval_paths.FILES if g.startswith("ccbridge/") and g.endswith(".py")]
    assert len(mods) > 40
    for m in (m.replace("*", "x") for m in mods):
        assert guarded(m) and guarded(f"{m}/__init__.py") and guarded(f"{m}.abi3.so"), m


def test_approvals_guard_every_script_of_the_page():
    """From index.html on, each script that a guarded one names: by its address, in a require, or in term.js's list of parts."""
    web = ROOT / "ccbridge" / "web"
    todo = re.findall(r'<script[^>]*\bsrc="/web/([^"]+)"', (web / "index.html").read_text(encoding="utf-8"))
    assert len(todo) > 10
    seen = set()
    while todo:
        name = todo.pop()
        if name in seen or not (web / name).is_file():
            continue
        seen.add(name)
        text = (web / name).read_text(encoding="utf-8")
        todo += re.findall(r"""["'`]/web/([\w./-]+\.js)\b""", text) + re.findall(r"""["'`]\./([\w./-]+\.js)["'`]""", text)
        if name == "term.js":
            parts = re.search(r"\bPARTS = \[([^\]]+)\]", text).group(1)
            todo += [f"term_{p}.js" for p in re.findall(r'"(\w+)"', parts)]
    assert {"board.js", "approvals.js", "term.js", "term_core.js", "people.js", "vendor/xterm/xterm.js"} <= seen
    assert [n for n in sorted(seen) if not guarded(f"ccbridge/web/{n}")] == []
    assert [p for p in web.rglob("*.js") if not guarded(p.relative_to(ROOT).as_posix())] == []


def imported(text):
    """The modules of ccbridge that a module names in an import, at its top or late."""
    out = set()
    for n in ast.walk(ast.parse(text)):
        if isinstance(n, ast.ImportFrom) and (n.level or (n.module or "").split(".")[0] == "ccbridge"):
            parts = [p for p in (n.module or "").split(".") if p and p != "ccbridge"]
            out |= {parts[0]} if parts else {a.name for a in n.names}
        elif isinstance(n, ast.Import):
            out |= {a.name.split(".")[1] for a in n.names if a.name.startswith("ccbridge.")}
    return {m for m in out if (ROOT / "ccbridge" / f"{m}.py").is_file()}


# the approval and the check of the caller; who vouches for the window; the window's own program
READ = ["approvals", "webapproval", "store_door_rights", "webask", "proctree", "termauth", "boardvouch", "boardforward", "term_start", "term_server",
        *sorted(p.stem for p in (ROOT / "ccbridge").glob("deskapp*.py") if p.stem != "deskapp_install")]


@pytest.mark.parametrize("module", READ)
def test_approvals_guard_a_new_import_is_guarded_or_explained(module):
    got = imported((ROOT / "ccbridge" / f"{module}.py").read_text(encoding="utf-8"))
    assert got, "nothing was read"
    new = sorted(m for m in got if not guarded(f"ccbridge/{m}.py") and not approval_paths.NOT_GUARDS.get(m))
    assert not new, f"{module} imports {new}: into approval_paths.GUARDS, or with a reason into NOT_GUARDS"


def test_approvals_guard_the_import_reader_sees_each_form():
    text = "from . import config, jobs as j\nfrom .orch_base import x\ndef f():\n    from ccbridge import store\n    import ccbridge.tasks\n    import os\n"
    assert imported(text) == {"config", "jobs", "orch_base", "store", "tasks"}


def test_approvals_guard_reviews_do_not_hear_of_it():
    """Neither the setting nor the rule's own list grew: the need of a review and its cost are as before."""
    free = "ccbridge/webapproval.py"
    cfg = config.DEFAULTS
    assert guarded(free)
    assert not any(review_need.glob_re(g).match(free) for g in (*cfg["review_risk_paths"]["ccbridge"], *merge_rule.MERGE_RISK))
    readers = [p.name for p in (ROOT / "ccbridge").glob("**/*.py") if "approval_paths" in p.read_text(encoding="utf-8")]
    assert sorted(readers) == ["approval_paths.py", "approvals.py"]


class TestApprovalsGuardQueue(Base):
    def change(self, files):
        t = self.task("g", files)
        self.commit_in(t, "ccbridge/plain2.py", "1\n")
        return approvals.risk_files(config.load(), str(self.repo), "main", git("rev-parse", t.data["branch"], cwd=self.repo).strip())

    def test_approvals_guard_the_setting_cannot_take_them_away(self):
        for setting in ({"proj": []}, {"proj": ["other/**"]}, {}):
            self.write_cfg(**dict(RISK, review_risk_paths=setting))
            with self.subTest(setting):
                files = {"ccbridge/webapproval.py": "1\n", "ccbridge/plain.py": "1\n", "deploy/factory/x.sh": "1\n"}
                self.assertEqual(sorted(self.change(files)), ["ccbridge/webapproval.py", "deploy/factory/x.sh"])

    def test_approvals_guard_an_added_file_or_link_is_seen(self):
        self.write_cfg(**dict(RISK, review_risk_paths={"proj": []}))
        t = self.task("g", {"ccbridge/approvals/__init__.py": "1\n", "contextlib.py": "1\n", "elsewhere/x.py": "1\n"})
        wt = Path(tasks.resolve(t.id).data["workdir"])
        os.symlink("elsewhere", wt / "json")
        os.symlink("../elsewhere", wt / "ccbridge" / "config")
        self.commit_in(t, "ccbridge/plain.py", "1\n")
        got = approvals.risk_files(config.load(), str(self.repo), "main", git("rev-parse", t.data["branch"], cwd=self.repo).strip())
        self.assertEqual(sorted(got), ["ccbridge/approvals/__init__.py", "ccbridge/config", "contextlib.py", "json"])

    def test_approvals_guard_such_a_change_waits_in_the_queue(self):
        self.write_cfg(**dict(RISK, review_risk_paths={"proj": ["other/**"]}))
        t = self.task("g", {"ccbridge/store_people.py": "1\n"})
        before = self.main_tree()
        self.enqueue(t)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual((self.main_tree(), self.waits(t)["files"]), (before, ["ccbridge/store_people.py"]))
        self.click(t)
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(self.results()[t.id]["state"], "done")
