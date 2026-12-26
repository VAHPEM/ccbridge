# -*- coding: utf-8 -*-
"""A review finding's check runs the named tests with `ccbridge test` for a task that is told of it; else as before."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_loop import ReviewBase, verify_cmd  # noqa: E402

from ccbridge import contract, orch_review, testenv_broker  # noqa: E402

TESTS = ["tests/test_t.py::test_a"]
IN = "ccbridge test -- python -m pytest -q -p no:cacheprovider tests/test_t.py::test_a"


class TestReviewVerifyInTestEnv(ReviewBase):
    def setUp(self):
        super().setUp()
        linux = mock.patch.object(testenv_broker.sys, "platform", "linux")     # the broker is Linux's
        linux.start()
        self.addCleanup(linux.stop)

    def applied(self, listed):
        """-> (the check of the finding's problem, the demo's path), with the implementer's repository in test_env or not."""
        impl, rev = self.reviewed([{"id": "F1", "severity": "high", "title": "t", "where": "a.py:1", "demo": "F1_demo.sh",
                                    "tests": TESTS}])
        cfg = self.home / "config.json"
        data = json.loads(cfg.read_text()) if cfg.exists() else {}
        data["test_env"] = [Path(impl.data["repo"]).name if listed else "elsewhere"]
        cfg.write_text(json.dumps(data))
        self.apply(impl, rev, check=True)
        demo = str(impl.p("reviews") / rev.id / "F1_demo.sh")
        return self.prob(impl, "P2")["verify_cmd"], demo

    def test_review_verify_in_test_env_in(self):
        cmd, demo = self.applied(True)
        self.assertEqual(cmd, verify_cmd(demo, TESTS, True))
        self.assertTrue(cmd.endswith(" && " + IN), cmd)
        self.assertIn("grep -q '^FIXED'", cmd)                  # the demo part stays
        self.assertNotIn("$py", cmd)

    def test_review_verify_in_test_env_not_in_is_as_before(self):
        cmd, demo = self.applied(False)
        before = (f"( {orch_review.on_copy(demo, orch_review.CANDIDATE)} ) | grep -q '^FIXED' && cd {orch_review.CANDIDATE} && "
                  f"{{ {orch_review.REPO_PYTHON}; $py -m pytest -q -p no:cacheprovider {shlex.quote(TESTS[0])}; }}")
        self.assertEqual(cmd, before)


@pytest.mark.skipif(not shutil.which("rsync"), reason="the check copies the tree with rsync")
@pytest.mark.parametrize("code", [0, 1])
def test_review_verify_in_test_env_a_failing_test_fails_the_check(tmp_path, code):
    """The check run by sh: a `ccbridge` on PATH stands for the container and ends with the tests' exit code."""
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "ccbridge"
    fake.write_text(f'#!/bin/sh\necho "$PWD $*" > {shlex.quote(str(tmp_path / "said"))}\nexit {code}\n')
    demo = tmp_path / "demo.sh"
    demo.write_text("#!/bin/sh\necho FIXED\nexit 1\n")
    fake.chmod(0o755)
    demo.chmod(0o755)
    tree = tmp_path / "a tree"
    tree.mkdir()
    env = dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}", BEACON_CANDIDATE=str(tree))
    r = subprocess.run(["/bin/sh", "-c", verify_cmd(str(demo), TESTS, True)], cwd=str(tree), env=env, timeout=60)
    assert r.returncode == code
    assert (tmp_path / "said").read_text() == f"{tree} {IN[len('ccbridge '):]}\n"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="`ccbridge test` runs on Linux only")
def test_review_verify_in_test_env_fits_the_readme_example(tmp_path):
    """The container runs env.json's `command` plus what follows `--`: with the README's env.json that is one pytest run,
    for the written check, for the worker's example and for every example the README gives."""
    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Tests in a container", 1)[1].split("\n## ", 1)[0]
    setup = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
    written = verify_cmd("demo.sh", TESTS, True).rsplit(" && ", 1)[1]
    said = [c for c in re.findall(r"`(ccbridge test [^`]*)`", section + contract.TEST_ENV_RULE)
            if "-- " in c and "ARGS" not in c and "<command>" not in c]
    assert len(said) >= 2, said
    (tmp_path / "tests").mkdir()
    for name in ("test_t.py", "test_x.py"):
        (tmp_path / "tests" / name).write_text("def test_a():\n    pass\n")
    (tmp_path / "bin").mkdir()                              # the image's `python`
    python = tmp_path / "bin" / "python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o755)
    env = dict(os.environ, PATH=f"{python.parent}:{os.environ['PATH']}", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(Path(pytest.__file__).resolve().parents[1]))
    env.pop("PYTEST_ADDOPTS", None)
    runs = [shlex.split(c.split("-- ", 1)[1]) for c in [written] + said] + [setup["default"]]
    for args in runs:
        r = subprocess.run(setup["command"] + args, cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, (setup["command"] + args, r.stdout, r.stderr)
