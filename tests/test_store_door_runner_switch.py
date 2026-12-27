# -*- coding: utf-8 -*-
"""A job's runner at the door (docs/design/STORE.md 3.2, "The runner at the door"): real runners, started by real commands. With config `door` on none of
them opens a database connection, loads the client or reads a password, from its start to the end of its job; with it off nothing is different."""
import json
import os

import door_case
import store_both
import test_ccbridge
from timing_gate import sitecustomize

from ccbridge import jobs

# In front of the suite's own `sitecustomize`: a runner notes each thing it opens that belongs to the store's direct way.
LOOK = """
import os, sys
if "_runner" in getattr(sys, "orig_argv", ()) and "-I" not in sys.orig_argv:
    out = os.open(%(out)r, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    def look(event, args):
        what = None
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            p = os.fsdecode(args[0])
            if p.endswith((".pass", "/server.json")):
                what = "file " + os.path.basename(p)
        elif event == "socket.connect":
            what = "PGSQL" if "PGSQL" in str(args[1]) else "door" if str(args[1]).endswith("door.sock") else None
        elif event == "import" and args[0] == "psycopg2":
            what = "client"
        if what:
            os.write(out, (what + "\\n").encode())
    sys.addaudithook(look)
    os.write(out, b"runner\\n")
exec(compile(open(%(real)r).read(), %(real)r, "exec"), {"__name__": "sitecustomize", "__file__": %(real)r})
"""


class Real(store_both.StoreOn, test_ccbridge.Base):
    def setUp(self):
        super().setUp()
        self.opened = self.tmp / "opened.txt"
        d = self.tmp / "look"
        d.mkdir()
        (d / "sitecustomize.py").write_text(LOOK % {"out": str(self.opened), "real": os.path.join(sitecustomize.HERE, "sitecustomize.py")})
        self.env["PYTHONPATH"] = os.pathsep.join([str(d), self.env["PYTHONPATH"]])

    def door(self):
        c = door_case.opened(self.home)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)

    def job(self, prompt="# Fix a.py\nmake it work", **env):
        self.cc_done("run", "--cwd", str(self.project), "--prompt", prompt, extra_env=env)
        return jobs.resolve()

    def rows(self, j):
        state, result, ended, now_ = self.db.admin("SELECT state, result, ended IS NOT NULL, now_text FROM jobs WHERE id = %s", (j.id,))[0]
        return state, ended, (result or {}).get("status"), self.db.admin(
            "SELECT kind, from_role, replace(actor, job_id, 'J'), trust, person, text FROM events WHERE job_id = %s ORDER BY id", (j.id,)), now_

    def saw(self):
        return self.opened.read_text().split("\n")[:-1]


class TestStoreDoorRunnerSwitch(Real):
    def test_store_door_runner_switch_no_connection_and_no_password_and_the_same_rows(self):
        j = self.job()
        direct = self.rows(j)
        self.assertIn("PGSQL", self.saw())                      # the look sees the direct way
        self.assertNotIn("door", self.saw())
        self.opened.unlink()
        self.door()
        j = self.job()
        through = self.rows(j)
        self.assertEqual(through[0], "done", j.p("runner.log").read_text())
        self.assertEqual(set(self.saw()), {"runner", "door"}, j.p("runner.log").read_text())
        self.assertEqual(direct[:3], ("done", True, "done"))
        self.assertEqual(json.dumps(direct[3][1:]), json.dumps(through[3][1:]))      # the first one is the starter's
        self.assertEqual(direct[:3], through[:3])
        self.assertEqual([p.name for p in (self.home / "spool").glob("*")], [])
        self.assertNotIn("the store does not take", j.p("runner.log").read_text())
