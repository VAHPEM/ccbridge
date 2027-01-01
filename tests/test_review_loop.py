# -*- coding: utf-8 -*-
"""`ccbridge review new` / `review apply`: the independent review loop in two commands (G-11 B2). Against the fake
beacon (tests/fake_beacon); demos and verifies run for real through /bin/sh. Every test name contains `rl`."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_problem_cmds import ProblemBase, WORKER_VAR  # noqa: E402

from ccbridge import config, review_check, tasks  # noqa: E402
from ccbridge.orch_review import CHECKER, verify_cmd  # noqa: E402

DEMO = """#!/bin/sh
# hermetic: looks at one file of the tree given as $1
tree="${{1:-review/tree}}"
if [ -e "$tree/{marker}" ]; then echo "checked $tree"; echo FIXED; exit 1; fi
echo "checked $tree"; echo DEFECT; exit 0
"""
NOT_REPRO = "#!/bin/sh\necho FIXED\nexit 1\n"


def finding(fid, sev="medium", title="the parser drops the last line", tests=()):
    return {"id": fid, "severity": sev, "title": title, "where": "ccbridge/x.py:12", "demo": f"{fid}_demo.sh",
            "tests": list(tests)}


def write_review(folder, findings, demos=None, mode=0o755, summary="F1 medium: the parser; checked x"):
    """A review/ folder keeping the contract. demos: {id: script text} (default: DEFECT until `fixed_<id>.txt`)."""
    folder = Path(folder)
    (folder / "tree").mkdir(parents=True, exist_ok=True)
    (folder / "tree" / "big.txt").write_text("the reviewer's copy of the tree\n")
    (folder / "SUMMARY.md").write_text(summary + "\n")
    (folder / "findings.json").write_text(json.dumps(findings))
    for f in findings:
        (folder / f"{f['id']}.md").write_text(f"# {f['id']}\nWhat: {f['title']}.\nWhere: {f['where']}\n"
                                              f"Severity: {f['severity']}\nFix: keep it.\n")
        d = folder / f"{f['id']}_demo.sh"
        d.write_text((demos or {}).get(f["id"]) or DEMO.format(marker=f"fixed_{f['id']}.txt"))
        d.chmod(mode)
    return folder


class ReviewBase(ProblemBase):
    def review_new(self, impl, *more, check=True, extra_env=None):
        before = {t.id for t in tasks.all_tasks()}
        p = self.cc("review", "new", impl.id, *more, check=check, extra_env=extra_env)
        made = [t for t in tasks.all_tasks() if t.id not in before]
        return (made[0] if made else None), p

    def reviewed(self, findings, demos=None):
        """An implementer whose first job ended and a review of it that ended with `findings` in review/."""
        impl = self.settled_task()
        rev, _ = self.review_new(impl)
        rev = self.settle(rev)
        write_review(Path(rev.data["workdir"]) / "review", findings, demos)
        return impl, rev

    def apply(self, impl, rev, *more, check=False, extra_env=None):
        return self.cc("review", "apply", impl.id, "--review", rev.id, *more, check=check, extra_env=extra_env)

    def snapshot(self, impl, rev):
        return (len(self.events(impl)), impl.read("spec.md"), impl.read("decisions.md"),
                (impl.p("reviews")).exists(), tasks.resolve(rev.id).status(), impl.data.get("reviews"))


class TestReviewNew(ReviewBase):
    def test_rl_review_new_spec_and_checklist(self):
        impl = self.settled_task()
        rev, p = self.review_new(impl, "--focus", "hunt the double teardown", "--tests", "tests/a.py tests/b.py")
        self.assertIn(f"review apply {impl.id} --review {rev.id}", p.stdout)
        d, wd = rev.data, impl.data["workdir"]
        self.assertEqual(d["review_of"], impl.id)
        self.assertTrue(d["worktree"])                       # its own worktree
        self.assertNotEqual(d["workdir"], wd)
        self.assertFalse(d.get("ab_experiment"))
        spec = rev.read("spec.md")
        for want in (f"git -C {wd} diff", f"git -C {wd} status --porcelain",
                     f"rsync -a --exclude .claude --exclude .mcp.json --exclude .git {wd}/ review/tree/",
                     "hunt the double teardown", "tests/a.py tests/b.py", str(impl.p("spec.md"))):
            self.assertIn(want, spec)
        rules = " ".join((rev.last_job.p("append_prompt.txt")).read_text().split())
        for want in ("read-only for you", "with a fresh view", "review/findings.json", "review/SUMMARY.md",
                     "review/F<n>.md", "review/F<n>_demo.sh", "prints a line starting with `DEFECT` and exits 0",
                     "prints `FIXED` and exits 1"):
            self.assertIn(want, rules)
        ck = rev.read("checklist.md")
        self.assertIn("P1: review/SUMMARY.md", ck)
        self.assertIn("P2: every finding has review/F<n>.md", ck)
        self.assertIn("review_check/review_check-", ck)
        self.assertIn(f"review new {rev.id}", impl.read("decisions.md"))
        self.assertEqual(rev.data["model"], "opus")

    def test_rl_review_new_plan_model_focus_file(self):
        ck = self.tmp / "plan.md"
        ck.write_text("# Plan\n- [ ] P1 the work\n")
        before = {t.id for t in tasks.all_tasks()}
        self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo))
        plan = self.only_new_task(before)
        impl = self.settle(self.new_task(None, None, "--plan", plan.id, "--step", "P1")[0])
        focus = self.tmp / "focus.md"
        focus.write_text("look at the queue order\n")
        rev, _ = self.review_new(impl, "--focus-file", str(focus), "--model", "claude-opus-5-6")
        self.assertEqual((rev.data["plan"], rev.data["model"]), (plan.id, "claude-opus-5-6"))
        self.assertIn("look at the queue order", rev.read("spec.md"))
        _, p = self.review_new(impl, "--focus", "a", "--focus-file", str(focus), check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not both", p.stderr)

    def test_rl_a_new_task_is_found_beside_a_later_id(self):
        """A plan made in the same second can sort after the new task: the helpers still return theirs."""
        old = self.new_plan()
        later = old.dir.with_name("t9999-999999-a-later-plan")
        old.dir.rename(later)
        data = json.loads((later / "task.json").read_text())
        (later / "task.json").write_text(json.dumps(dict(data, id=later.name)))
        self.assertEqual(tasks.resolve().id, later.name)
        impl = self.settled_task()
        self.assertNotIn(impl.id, (later.name, old.id))
        rev, _ = self.review_new(impl)
        self.assertEqual(rev.data["review_of"], impl.id)
        self.assertNotEqual(self.new_plan().id, later.name)
        self.settle(rev)

    def test_review_new_belongs_to_the_owner_of_the_reviewed_task(self):
        """A review started by another identity (a tick / watch round by rule) still belongs to the reviewed
        task's owner: its plan's owner when it has a plan, else its own owner; no known owner: the caller."""
        ck = self.tmp / "plan.md"
        ck.write_text("# Plan\n- [ ] P1 the work\n")
        before = {t.id for t in tasks.all_tasks()}
        self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo),
                extra_env={"CCBRIDGE_ORCH": "app:planowner"})
        plan = self.only_new_task(before)
        self.assertEqual(plan.data["owner"], "app:planowner")
        impl = self.settled_task("--plan", plan.id, "--step", "P1", extra_env={"CCBRIDGE_ORCH": "app:implowner"})
        rev, _ = self.review_new(impl, extra_env={"CCBRIDGE_ORCH": "app:other"})
        self.assertEqual(rev.data["owner"], "app:planowner")
        impl = self.settled_task(extra_env={"CCBRIDGE_ORCH": "app:implowner"})
        rev, _ = self.review_new(impl, extra_env={"CCBRIDGE_ORCH": "app:other"})
        self.assertEqual(rev.data["owner"], "app:implowner")
        impl = self.settled_task()
        impl.update(lambda d: d.pop("owner", None))
        rev, _ = self.review_new(impl, extra_env={"CCBRIDGE_ORCH": "app:caller"})
        self.assertEqual(rev.data["owner"], "app:caller")

    def test_rl_review_new_checklist_checker_runs(self):
        """The generated P3 verify (review_check as a script) passes a kept contract and names what is wrong."""
        good = write_review(self.tmp / "good" / "review", [finding("F1")])
        r = subprocess.run([sys.executable, CHECKER, "review"], cwd=str(good.parent), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        empty = write_review(self.tmp / "none" / "review", [], summary="no findings; checked x")
        self.assertEqual(review_check.check(str(empty))[1], [])
        bad = write_review(self.tmp / "bad" / "review", [finding("F1")], mode=0o644)
        r = subprocess.run([sys.executable, CHECKER, "review"], cwd=str(bad.parent), capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("F1_demo.sh is not executable", r.stdout)

    def test_rl_stable_checker_outlives_the_code(self):
        """P5: the checklist's P3 verify runs a copy of review_check.py under ccbridge's home, never the file of the
        checkout that ran `review new` (a task worktree that its finish removes)."""
        rev, _ = self.review_new(self.settled_task())
        line = next(x for x in rev.read("checklist.md").splitlines() if "review_check" in x)
        path = line.split("python3 ", 1)[1].rsplit(" review", 1)[0].strip("'")
        self.assertNotIn(CHECKER, line)
        self.assertTrue(path.startswith(str(config.home() / "review_check") + os.sep), path)
        self.assertEqual(Path(path).read_bytes(), Path(CHECKER).read_bytes())
        self.assertFalse(path.startswith(str(config.repo_root())))
        good = write_review(self.tmp / "good" / "review", [finding("F1")])
        r = subprocess.run(["/bin/sh", "-c", line.split("verify: ", 1)[1]], cwd=str(good.parent),
                           env=dict(os.environ, BEACON_CANDIDATE=""), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rev2, _ = self.review_new(self.settled_task())               # same code: the same copy, written once
        self.assertIn(path, rev2.read("checklist.md"))


class TestReviewApply(ReviewBase):
    def test_rl_apply_defect_becomes_problem_round_continue_finish(self):
        impl, rev = self.reviewed([finding("F1", tests=["tests/test_t.py::test_a"]),
                                   finding("F2", "low", "a second thing")], demos={"F2": NOT_REPRO})
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        dest = impl.p("reviews") / rev.id
        self.assertTrue((dest / "F1_demo.sh").exists() and os.access(dest / "F1_demo.sh", os.X_OK))
        self.assertFalse((dest / "tree").exists())                   # the reviewer's tree copy is not copied
        self.assertIn("F1: DEFECT -> P2 F1 (medium): the parser drops the last line", p.stdout)
        self.assertIn("F2: not reproduced", p.stdout)
        pr = self.prob(impl, "P2")
        self.assertEqual(pr["title"], "F1 (medium): the parser drops the last line")
        self.assertEqual(pr["verify_cmd"], verify_cmd(str(dest / "F1_demo.sh"), ["tests/test_t.py::test_a"]))
        self.assertEqual(len(self.ledger(impl)["problems"]), 2)        # F2: no problem
        spec = impl.read("spec.md")
        self.assertIn(f"## Round 2 (independent review {rev.id})", spec)
        self.assertIn("- F1 (medium) the parser drops the last line at ccbridge/x.py:12: problem P2", spec)
        self.assertIn("- F2 (low) a second thing at ccbridge/x.py:12: not reproduced", spec)
        dec = impl.read("decisions.md")
        self.assertIn("problem add P2", dec)
        self.assertIn("fails on the current code, as it should", dec)
        self.assertIn(f"{impl.id} continued", p.stdout)
        self.assertGreaterEqual(len(tasks.resolve(impl.id).data["jobs"]), 2)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")
        self.assertTrue(Path(rev.data["workdir"]).is_dir())           # --no-commit: the review's work stays
        self.assertIn("next:", p.stdout)

    def test_rl_apply_verify_fails_now_passes_once_fixed(self):
        impl, rev = self.reviewed([finding("F1")])
        self.assertEqual(self.apply(impl, rev).returncode, 0)
        wd = impl.data["workdir"]
        cmd = self.prob(impl, "P2")["verify_cmd"]
        self.settle(impl)
        sh = lambda: subprocess.run(["/bin/sh", "-c", cmd], cwd=wd, env=dict(os.environ, BEACON_CANDIDATE=""),
                                    capture_output=True).returncode  # noqa: E731
        self.assertNotEqual(sh(), 0)
        Path(wd, "fixed_F1.txt").write_text("fixed\n")
        self.assertEqual(sh(), 0)

    def test_rl_apply_named_tests_must_pass(self):
        demo = self.tmp / "d" / "F1_demo.sh"
        demo.parent.mkdir()
        demo.write_text(NOT_REPRO)
        demo.chmod(0o755)
        tree = self.tmp / "tree"
        (tree / "tests").mkdir(parents=True)
        (tree / "tests" / "test_t.py").write_text("def test_a():\n    assert OK\n")
        subprocess.run(["git", "init", "-q", str(tree)], check=True)    # a check with no candidate runs in a work tree only
        cmd = verify_cmd(str(demo), ["tests/test_t.py::test_a"])
        run = lambda: subprocess.run(["/bin/sh", "-c", cmd], cwd=str(tree), capture_output=True,  # noqa: E731
                                     env=dict(os.environ, BEACON_CANDIDATE="")).returncode
        self.assertNotEqual(run(), 0)                         # the demo prints FIXED, the named test fails
        (tree / "tests" / "test_t.py").write_text("def test_a():\n    assert True\n")
        self.assertEqual(run(), 0)

    def _picked(self, envs, code=0):
        """Run verify_cmd's check in a candidate (a space in its path) with stub interpreters. envs: {dir: has
        pytest}; "python3" comes from PATH. -> (which of them ran the named test, the check's exit code)."""
        root = Path(self.tmp, f"pick{len(list(self.tmp.glob('pick*')))}")
        cand, log = root / "cand dir", root / "ran"
        cand.mkdir(parents=True)

        def stub(path, name, has):
            path.parent.mkdir(parents=True)
            run = f'[ "$3" = --version ] && exit 0; echo {name} >> "{log}"; exit {code}' if has else "exit 1"
            path.write_text(f"#!/bin/sh\n{run}\n")
            path.chmod(0o755)
        for env, has in envs.items():
            stub(cand / env / "bin" / "python", env, has)
        stub(root / "path" / "python3", "python3", True)
        demo = root / "F1_demo.sh"
        demo.write_text(NOT_REPRO)
        demo.chmod(0o755)
        r = subprocess.run(["/bin/sh", "-c", verify_cmd(str(demo), ["tests/test_t.py::test_a"])], cwd=str(root),
                           env=dict(os.environ, BEACON_CANDIDATE=str(cand),
                                    PATH=f"{root / 'path'}{os.pathsep}{os.environ['PATH']}"), capture_output=True)
        return log.read_text().split() if log.exists() else [], r.returncode

    def test_rl_repo_python_own_environment(self):
        self.assertEqual(self._picked({".venv": True}), ([".venv"], 0))
        self.assertEqual(self._picked({"venv": True}), (["venv"], 0))
        self.assertEqual(self._picked({".venv": True, "venv": True}), ([".venv"], 0))
        self.assertEqual(self._picked({".venv": True}, code=3), ([".venv"], 3))        # the tests' exit code

    def test_rl_repo_python_none_or_without_pytest(self):
        self.assertEqual(self._picked({}), (["python3"], 0))
        self.assertEqual(self._picked({}, code=3), (["python3"], 3))
        self.assertEqual(self._picked({".venv": False}), (["python3"], 0))
        self.assertEqual(self._picked({".venv": False, "venv": True}), (["venv"], 0))

    def test_rl_apply_not_reproduced_only_lists(self):
        impl, rev = self.reviewed([finding("F1")], demos={"F1": NOT_REPRO})
        jobs_before = len(impl.data["jobs"])
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("F1: not reproduced", p.stdout)
        self.assertEqual(len(self.ledger(impl)["problems"]), 1)
        self.assertEqual(len(tasks.resolve(impl.id).data["jobs"]), jobs_before)     # not continued
        self.assertEqual(tasks.resolve(rev.id).status(), "done")


class TestReviewRound2(ReviewBase):
    def test_rl_partial_add_then_retry_records_it(self):
        """F1 of the review: the helper dies after creating the problem; the retry adopts it, sets its verify and
        records it (no duplicate-title refusal forever)."""
        impl, rev = self.reviewed([finding("F1")])
        p1 = self.apply(impl, rev, extra_env={"FAKE_SET_VERIFY_EXIT": "1"})
        self.assertNotEqual(p1.returncode, 0, p1.stdout)
        self.assertIn("retry F1", p1.stdout + p1.stderr)
        self.assertNotIn("every finding was already applied", p1.stdout + p1.stderr)
        p2 = self.apply(impl, rev)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        f1 = [p for p in self.ledger(impl)["problems"] if p["title"].startswith("F1 ")]
        self.assertEqual(len(f1), 1)
        self.assertEqual(tasks.resolve(impl.id).data["reviews"][rev.id]["findings"], {"F1": f1[0]["id"]})
        self.assertIn("adopted the existing", p2.stdout)
        self.assertTrue(self.prob(impl, f1[0]["id"]).get("verify_cmd"))
        self.assertIn(f"problem {f1[0]['id']}", impl.read("spec.md"))

    def test_rl_adopted_proposed_problem_is_not_recorded(self):
        """An adopted problem still `proposed` (its accept failed) is reported NOT finished with the accept command,
        so `_apply` leaves it unrecorded and a retry picks it up."""
        from unittest import mock
        from ccbridge import orch_review
        impl = self.settled_task()
        p = {"id": "P2", "status": "proposed", "verify_cmd": "x", "title": "F1 (medium): t"}
        with mock.patch.object(orch_review, "_find", return_value=p), \
                mock.patch.object(orch_review, "add_problem") as add:
            pid, note, live = orch_review._add({}, impl, "F1 (medium): t", "r", "v", "w")
        add.assert_not_called()
        self.assertEqual((pid, live), ("P2", True))
        self.assertTrue(note.startswith("NOT finished"), note)
        self.assertIn(f"ccbridge accept {impl.id} P2", note)

    def test_rl_apply_refuses_a_task_that_is_not_a_review(self):
        """F2: --review given an ordinary task (no review_of) is refused before anything is read or finished."""
        impl, other = self.settled_task(), self.settled_task()
        write_review(Path(other.data["workdir"]) / "review", [])
        before = self.snapshot(impl, other)
        p = self.apply(impl, other)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("is not a review task", p.stderr)
        self.assertEqual(self.snapshot(impl, other), before)

    def test_rl_apply_demo_cannot_write_into_the_tree(self):
        """F3: the demo (and the verify's pre-run) get a throw-away copy of the implementer's tree as $1."""
        writer = ("#!/bin/sh\ntree=\"${1:-review/tree}\"\necho scratch > \"$tree/review_scratch.txt\"\n"
                  "test -e \"$tree/marker.txt\" || { echo nocopy; exit 1; }\necho DEFECT\nexit 0\n")
        impl, rev = self.reviewed([finding("F1")], demos={"F1": writer})
        Path(impl.data["workdir"], "marker.txt").write_text("in the tree\n")
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("F1: DEFECT -> P2", p.stdout)                   # the copy holds the tree's files
        self.assertFalse(Path(impl.data["workdir"], "review_scratch.txt").exists())

    def test_rl_apply_defect_prefix(self):
        """A demo line starting with DEFECT (word boundary) and exit 0 is reproduced; NODEFECT, DEFECTIVE, exit 1 not:
        they show nothing either way."""
        demos = {"F1": "#!/bin/sh\necho 'DEFECT: rc=0 task=created'\nexit 0\n",
                 "F2": "#!/bin/sh\necho NODEFECT\nexit 0\n",
                 "F3": "#!/bin/sh\necho DEFECTIVE\nexit 0\n",
                 "F4": "#!/bin/sh\necho 'DEFECT: x'\nexit 1\n"}
        impl, rev = self.reviewed([finding(f"F{i}") for i in range(1, 5)], demos=demos)
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("F1: DEFECT -> P2", p.stdout)
        self.assertIn("DEFECT: rc=0 task=created", p.stdout)
        for fid in ("F2", "F3", "F4"):
            self.assertIn(f"{fid}: undecided", p.stdout)

    def test_rl_apply_defect_prefix_long_output(self):
        """A DEFECT line followed by 20 more lines still counts; an undecided summary is bounded, one line."""
        demos = {"F1": "#!/bin/sh\necho 'DEFECT: early'\ni=0; while [ $i -lt 20 ]; do echo \"line $i\"; i=$((i+1)); done\nexit 0\n",
                 "F2": "#!/bin/sh\npython3 -c 'print(\"y\" * 5000)'\nexit 1\n"}
        impl, rev = self.reviewed([finding("F1"), finding("F2")], demos=demos)
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("F1: DEFECT -> P2", p.stdout)
        self.assertIn("F2: undecided", p.stdout)
        self.assertNotIn("y" * 200, p.stdout)


class TestReviewEdges(ReviewBase):
    def test_rl_malformed_findings_refused_change_nothing(self):
        impl, rev = self.reviewed([finding("F1")])
        folder = Path(rev.data["workdir"]) / "review"
        cases = [("findings.json", "{not json", "not valid JSON"),
                 ("findings.json", json.dumps([{"id": "F1"}]), "lacks severity"),
                 ("findings.json", json.dumps([dict(finding("F1"), severity="huge")]), "severity 'huge'")]
        for name, text, why in cases:
            keep = (folder / name).read_text()
            (folder / name).write_text(text)
            before = self.snapshot(impl, rev)
            p = self.apply(impl, rev)
            self.assertEqual(p.returncode, 2, p.stdout)
            self.assertIn(why, p.stderr)
            self.assertIn("nothing was changed", p.stderr)
            self.assertEqual(self.snapshot(impl, rev), before)
            (folder / name).write_text(keep)

    def test_rl_malformed_demo_missing_or_not_executable(self):
        impl, rev = self.reviewed([finding("F1")])
        demo = Path(rev.data["workdir"]) / "review" / "F1_demo.sh"
        demo.chmod(0o644)
        before = self.snapshot(impl, rev)
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 2)
        self.assertIn("F1_demo.sh is not executable", p.stderr)
        demo.unlink()
        p = self.apply(impl, rev)
        self.assertIn("F1_demo.sh is missing", p.stderr)
        self.assertEqual(self.snapshot(impl, rev), before)

    def test_rl_idempotent_second_apply_adds_nothing(self):
        impl, rev = self.reviewed([finding("F1")])
        self.assertEqual(self.apply(impl, rev).returncode, 0)
        self.settle(impl)
        n, spec = len(self.ledger(impl)["problems"]), impl.read("spec.md")
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("F1: already applied (P2); nothing added", p.stdout)
        self.assertIn("no new round", p.stdout)
        self.assertEqual((len(self.ledger(impl)["problems"]), impl.read("spec.md")), (n, spec))

    def test_rl_skip_recorded_in_round(self):
        impl, rev = self.reviewed([finding("F1"), finding("F2", "low", "a style nit")])
        p = self.apply(impl, rev, "--skip", "F2")
        self.assertEqual(p.returncode, 2)                     # --skip without its --why
        p = self.apply(impl, rev, "--skip", "F9", "--why", "not a real finding")
        self.assertIn("F9: no such finding", p.stderr)
        p = self.apply(impl, rev, "--skip", "F2", "--why", "out of scope per the spec")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("F2: skipped (out of scope per the spec)", p.stdout)
        self.assertIn("- F2 (low) a style nit at ccbridge/x.py:12: skipped: out of scope per the spec; no problem",
                      impl.read("spec.md"))
        self.assertEqual([x["title"][:2] for x in self.ledger(impl)["problems"][1:]], ["F1"])

    def test_rl_no_findings_no_round(self):
        impl, rev = self.reviewed([])
        spec = impl.read("spec.md")
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("no findings: no round", p.stdout)
        self.assertEqual(impl.read("spec.md"), spec)
        self.assertEqual(tasks.resolve(rev.id).status(), "done")

    def test_rl_worker_refused_both_commands(self):
        impl, rev = self.reviewed([finding("F1")])
        before = self.snapshot(impl, rev)
        n = len(tasks.all_tasks())
        for var in (WORKER_VAR, "CLAUDECODE"):
            _, p = self.review_new(impl, check=False, extra_env={var: "1"})
            self.assertEqual(p.returncode, 2)
            self.assertIn("refused", p.stderr)
            p = self.apply(impl, rev, extra_env={var: "1"})
            self.assertEqual(p.returncode, 2)
            self.assertIn("refused", p.stderr)
        self.assertEqual((len(tasks.all_tasks()), self.snapshot(impl, rev)), (n, before))

    def test_rl_finished_or_abandoned_impl_refused(self):
        impl, rev = self.reviewed([finding("F1")])
        self.cc("task", "finish", impl.id, "--no-commit")
        before = self.snapshot(impl, rev)
        _, p = self.review_new(impl, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("already done", p.stderr)
        p = self.apply(impl, rev)
        self.assertEqual(p.returncode, 2)
        self.assertIn("already done", p.stderr)
        self.assertEqual(self.snapshot(impl, rev), before)
        other = self.settled_task()
        self.cc("task", "abandon", other.id, "--why", "not needed any more")
        _, p = self.review_new(other, check=False)
        self.assertIn("already abandoned", p.stderr)
