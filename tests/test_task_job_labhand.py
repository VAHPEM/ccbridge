"""G-9 T29: a task's job meta carries allow_labhand / mast, so the worker MCP trim keeps `labhand` for an
--allow-labhand task without Mast (and only then). Hermetic: scratch CLAUDE_CONFIG_DIR, new_job stubbed."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccbridge import config, jobs, orch_reqtasks, orch_tasks, resources  # noqa: E402

import plugin_checkouts  # noqa: E402

mast_guard, mast_sandbox, mast_taint = (plugin_checkouts.mast(m) for m in ("mast_guard", "mast_sandbox", "mast_taint"))


class T:
    def __init__(self, d):
        self.id, self.data = "t-x", d

    def update(self, *a, **k):
        pass


class TaskJobLabhand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        json.dump({"mcpServers": {"labhand": {"command": "/bin/true", "args": []}}},
                  open(os.path.join(self.d, ".claude.json"), "w"))
        self.env = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.d, "HOME": self.d})
        self.env.start()
        self.got = {}
        self.cfg = dict(config.load(), max_parallel=99)
        for p in (mock.patch.object(orch_reqtasks, "start_refusal", lambda d: None),
                  mock.patch.object(resources, "blockers", lambda *a, **k: []),
                  mock.patch.object(resources, "_race_hook", lambda *a, **k: None),
                  mock.patch.object(jobs, "active_jobs", lambda: []),
                  mock.patch.object(jobs, "new_job", self.fake)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def fake(self, title, kind, **kw):
        self.got.clear()
        self.got.update(kw)
        return "job"

    def make(self, **data):
        data = dict({"title": "x"}, **data)
        orch_tasks._new_task_job(T(data), data, self.d, "/run", "/bh", "/bpy", self.cfg)
        return dict(self.got, cwd=self.d)

    def test_task_job_labhand_without_mast_keeps_server(self):
        meta = self.make(allow_labhand=True, mast=None)
        self.assertIs(meta["allow_labhand"], True)
        self.assertIsNone(meta["mast"])
        self.assertIn("labhand", mast_sandbox.worker_mcp_servers(meta))

    def test_task_job_labhand_with_mast_drops_server(self):
        meta = self.make(allow_labhand=True, mast={"policy": "/p.toml"})
        self.assertEqual(meta["mast"], {"policy": "/p.toml"})
        self.assertNotIn("labhand", mast_sandbox.worker_mcp_servers(meta))

    def test_task_job_labhand_off_gets_no_server(self):
        meta = self.make()
        self.assertIs(meta["allow_labhand"], False)
        self.assertNotIn("labhand", mast_sandbox.worker_mcp_servers(meta))

    def test_task_job_labhand_leaves_other_meta_alone(self):
        meta = self.make(holds=["kali"])
        extra = {k for k in meta if k not in ("allow_labhand", "mast")}
        self.assertEqual(meta["holds"], ["kali"])
        self.assertEqual(meta["task"], "t-x")
        self.assertEqual(extra, {k for k in extra if k != "allow_labhand"})

    def test_task_job_labhand_mast_readers_still_follow_the_task(self):
        job = mock.Mock(meta={"task": "t-x", "mast": {"policy": "/p"}})
        t = mock.Mock(data={"mast": {"policy": "/real"}, "mast_dir": "/md", "workdir": "/w"})
        with mock.patch("ccbridge.tasks.resolve", return_value=t):
            self.assertEqual(mast_taint.mast_info(job), ({"policy": "/real"}, "/md"))
            self.assertIs(mast_guard.context(job)["data"], t.data)


if __name__ == "__main__":
    unittest.main()
