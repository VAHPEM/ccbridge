# -*- coding: utf-8 -*-
"""The third lab machine (hold `ubuntu-desktop`, labhand host `ubuntu`): who holds what, and that free lab mode is never
reached while another task may use a machine of the lab's network.

The Mast plugin is a stand-in that decides as ccbridge-mast does: free only when the task holds every lab machine, else
strict with the reason; so the tests need no lab, no tomllib and no plugin checkout that knows the third machine."""
import json
import sys
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_resources import ResBase  # noqa: E402

from ccbridge import ext, health, jobs, resources, runner, untrusted, webruns  # noqa: E402

ALL = ["kali", "ubuntu-desktop", "windows-desktop"]
PAIR = "kali,windows-desktop"
PLUGIN = '''import os
API_VERSION = 1
LAB = {"kali": "kali", "windows-desktop": "windows", "ubuntu-desktop": "ubuntu"}
def wire_task(t, job, wd, run):
    if os.environ.get("FAKE_HOLD_RACE"):            # a `task hold` between the start's checks and the wiring
        t.update(holds=sorted(LAB))
    held = t.data.get("holds") or []
    gone = [m for h, m in LAB.items() if h not in held]
    rec = {"mode": "strict" if gone else "free", "hosts": [m for h, m in LAB.items() if h in held],
           "why": "this task does not hold " + ", ".join(gone) if gone else ""}
    t.update(mast_lab=rec)
    line = "lab mode: " + rec["mode"] + (": " + rec["why"] if gone else " on " + ", ".join(rec["hosts"]))
    t.note(line)
    return [line]
def check(*a, **kw):
    return {"policy": "/policy.toml", "bin": "mast"}
def mark_task_text(t, text):
    return text
''' + "".join(f"def {h}(*a, **kw):\n    return []\n" for h in ext.HOOKS["mast"]
              if h not in ("wire_task", "check", "mark_task_text"))


class LabBase(ResBase):
    LAB_OPT_OUT = False
    ROOM = {"CCBRIDGE_MAX_PARALLEL": "9"}

    def setUp(self):
        super().setUp()
        d = self.tmp / "plug" / "ccbridge_mast"
        d.mkdir(parents=True)
        (d / "__init__.py").write_text(PLUGIN)
        p = self.home / "config.json"
        cfg = json.loads(p.read_text()) if p.exists() else {}
        cfg["plugins"] = {"mast": str(d.parent)}
        p.write_text(json.dumps(cfg))

    def lab(self, holds, gate=None, env=None, check=True):
        """A lab task; `gate`: its job runs until release(gate)."""
        more = {"FAKE_BEACON_WAIT_FILE": self.go(gate)} if gate else {}
        return self.task("--allow-labhand", "--hold", holds, env=dict(self.ROOM, **more, **(env or {})), check=check)

    def loose(self, gate=None):
        """A task with the lab tools that names no hold."""
        more = {"FAKE_BEACON_WAIT_FILE": self.go(gate)} if gate else {}
        return self.task("--allow-labhand", env=dict(self.ROOM, **more))[0]

    def runs(self, t):
        self.assertEqual(t.status(), "running", t.data.get("queued_reason"))
        return t

    def waits(self, t, resource, holder):
        self.assertEqual(t.status(), "queued")
        self.assertIn(f"waiting for {resource} (held by {holder.id}", t.data["queued_reason"])


class TestFreeMode(LabBase):
    def test_third_machine_all_three_holds_get_free_mode(self):
        t, p = self.lab(",".join(ALL), "a")
        self.runs(t)
        self.assertEqual(t.data["mast_lab"], {"mode": "free", "hosts": ["kali", "windows", "ubuntu"], "why": ""})
        self.assertEqual(t.last_job.meta["holds"], ALL)
        self.assertIn(f"; lab hold {', '.join(ALL)}\n", p.stdout)
        self.assertNotIn(" added: ", p.stdout)
        self.release("a")

    def test_third_machine_nobody_takes_a_machine_while_a_free_task_runs(self):
        a, _ = self.lab(PAIR, "a")
        self.assertEqual(self.runs(a).data["mast_lab"]["mode"], "free")
        for hold in ("ubuntu-desktop", "kali", "windows-desktop", "utm"):
            t, _ = self.lab(hold)
            self.waits(t, hold, a)
            self.cc("task", "hold", t.id, "--clear")                # no longer ahead of the next one
        self.release("a")

    def test_third_machine_no_free_task_starts_while_a_machine_is_taken(self):
        for i, hold in enumerate(("ubuntu-desktop", "utm")):
            a, _ = self.lab(hold, f"a{i}")
            self.runs(a)
            b, _ = self.lab(PAIR)
            self.waits(b, hold, a)
            self.assertNotIn("mast_lab", b.data)
            self.cc("task", "hold", b.id, "--clear")
            self.release(f"a{i}")
            self.wait_job(a)

    def test_third_machine_one_machine_beside_utm_as_before(self):
        a, _ = self.lab("utm", "a")
        b, p = self.lab("ubuntu-desktop", "b")
        self.assertIn("; lab hold ubuntu-desktop\n", p.stdout)
        c, _ = self.lab("kali", "c")
        for t in (a, b, c):
            self.runs(t)
        for g in "abc":
            self.release(g)

    def test_third_machine_one_task_may_name_utm_and_the_machines(self):
        for i, holds in enumerate((PAIR + ",utm", ",".join(ALL) + ",utm")):
            t, _ = self.lab(holds, f"u{i}")
            self.assertEqual(self.runs(t).data["mast_lab"]["mode"], "free")
            self.assertEqual(t.last_job.meta["holds"], sorted(ALL + ["utm"]))
            self.release(f"u{i}")
            self.wait_job(t)

    def test_third_machine_free_and_utm_never_wait_for_each_other(self):
        """Queued in either order: the one ahead is free to start, the other says that it waits for it."""
        def queued(tid, *holds):
            return types.SimpleNamespace(id=tid, data={"holds": list(holds)})
        for machines in (ALL, PAIR.split(",")):
            free, utm = queued("t-free", *machines), queued("t-utm", "utm")
            for first, second in ((free, utm), (utm, free)):
                line = [first, second]
                self.assertEqual(resources.blockers(first.id, first.data["holds"], {}, line), [])
                got = resources.reason(resources.blockers(second.id, second.data["holds"], {}, line))
                self.assertEqual(got, f"waiting for utm: {first.id} queued earlier")

    def test_third_machine_free_and_utm_both_queued_both_run_in_the_end(self):
        for i, order in enumerate((("utm", PAIR), (PAIR, "utm"))):
            a, _ = self.lab("kali,utm", f"k{i}")
            self.runs(a)
            first, second = (self.lab(h)[0] for h in order)
            self.assertEqual((first.status(), second.status()), ("queued", "queued"))
            self.release(f"k{i}")
            self.wait_job(a)
            gate = {"FAKE_BEACON_WAIT_FILE": self.go(f"f{i}")}
            self.assertIn(f"started queued task {first.id}", self.tick(extra_env=dict(self.ROOM, **gate)).stdout)
            self.assertIn(f"queued: waiting for utm (held by {first.id}", self.cc("task", "show", second.id).stdout)
            self.assertEqual((first.status(), second.status()), ("running", "queued"))
            self.release(f"f{i}")
            self.wait_job(first)
            self.assertIn(f"started queued task {second.id}", self.tick(extra_env=self.ROOM).stdout)
            self.wait_job(second)

    def test_third_machine_a_waiting_free_task_is_not_overtaken(self):
        a, _ = self.lab("kali", "a")
        b, _ = self.lab(PAIR)
        self.waits(b, "kali", a)
        for hold in ("ubuntu-desktop", "utm"):
            c, _ = self.lab(hold)
            self.assertEqual(c.status(), "queued")
            self.assertIn(f"waiting for {hold}: {b.id} queued earlier", c.data["queued_reason"])
        self.release("a")

    def test_third_machine_no_free_mode_beside_a_lab_task_without_a_hold(self):
        a = self.runs(self.loose("a"))
        b, _ = self.lab(PAIR)
        self.waits(b, "lab tools", a)
        self.assertIn(f", job {a.last_job.id})", b.data["queued_reason"])
        self.assertNotIn("mast_lab", b.data)
        self.assertIn(f"lab tools\n  held by {a.id}", self.cc("resources").stdout)
        self.assertIn(f"waiting for lab tools (held by {a.id}", self.cc("task", "show", b.id).stdout)
        self.release("a")
        self.wait_job(a)
        gate = {"FAKE_BEACON_WAIT_FILE": self.go("b")}
        self.assertIn(f"started queued task {b.id}", self.tick(extra_env=dict(self.ROOM, **gate)).stdout)
        self.assertEqual(self.runs(b).data["mast_lab"]["mode"], "free")
        c = self.loose()                                            # the other direction
        self.waits(c, "whole lab", b)
        self.assertIn(f"queued: waiting for whole lab (held by {b.id}", self.cc("task", "show", c.id).stdout)
        self.release("b")
        self.wait_job(b)
        self.assertIn(f"started queued task {c.id}", self.tick(extra_env=self.ROOM).stdout)
        self.wait_job(c)

    def test_third_machine_resources_lists_a_waiter_without_a_hold(self):
        a = self.runs(self.loose("a"))
        b, _ = self.lab(PAIR)
        c = self.loose()                                            # behind the free one, which waits itself
        self.assertEqual((b.status(), c.status()), ("queued", "queued"))
        out = self.cc("resources").stdout
        part = out[out.index("whole lab"):].split("\n")
        self.assertEqual(part[1], "  free", out)
        self.assertIn(f"  waiting: {c.id} ", part[2])
        self.assertIn(f"waiting for whole lab: behind {b.id}", part[2])
        self.assertEqual(out.count(f"waiting: {c.id} "), 1, out)
        self.release("a")
        self.wait_job(a)

    def test_third_machine_the_run_board_names_a_bare_job(self):
        def shown(t):
            rows = webruns.runs_doc(str(self.tmp / "runs"), time.time())["runs"]
            return next(r["queued_reason"] for r in rows if r["id"] == t.id)
        self.cc("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), "--no-window", "--allow-labhand", "--no-mast",
                "--why", "test: a bare job", extra_env=dict(self.ROOM, FAKE_BEACON_WAIT_FILE=self.go("a")))
        j = jobs.resolve()
        b, _ = self.lab(PAIR)
        why = f"waiting for lab tools (held by no task, job {j.id})"
        self.assertEqual(b.data["queued_reason"], why)
        self.assertIn(why, shown(b))
        self.release("a")
        self.cc("wait", j.id, "--timeout", "120", "--interval", "0.1", check=False)
        self.assertNotIn("waiting for", shown(b) or "")             # an ended job holds nothing

    def test_third_machine_lab_tasks_without_a_hold_run_beside_strict_ones(self):
        ts = [self.loose("a"), self.loose("b"), self.lab("kali", "c")[0], self.lab("utm", "d")[0], self.loose("e")]
        for t in ts:
            self.runs(t)
        for g in "abcde":
            self.release(g)

    def test_third_machine_free_and_no_hold_both_queued_both_run_in_the_end(self):
        for i in (0, 1):
            k, _ = self.lab(PAIR, f"k{i}")
            self.runs(k)
            new = [self.loose, lambda: self.lab(PAIR)[0]]
            first, second = (make() for make in (new if i else new[::-1]))
            self.assertEqual((first.status(), second.status()), ("queued", "queued"))
            self.release(f"k{i}")
            self.wait_job(k)
            gate = {"FAKE_BEACON_WAIT_FILE": self.go(f"f{i}")}
            self.assertIn(f"started queued task {first.id}", self.tick(extra_env=dict(self.ROOM, **gate)).stdout)
            self.assertEqual((first.status(), second.status()), ("running", "queued"))
            self.release(f"f{i}")
            self.wait_job(first)
            self.assertIn(f"started queued task {second.id}", self.tick(extra_env=self.ROOM).stdout)
            self.wait_job(second)

    def test_third_machine_queued_without_a_hold_only_the_one_behind_waits(self):
        def queued(tid, *holds):
            return types.SimpleNamespace(id=tid, data={"holds": list(holds), "allow_labhand": True})

        def waits(t, line):
            return resources.reason(resources.blockers(t.id, resources.task_holds(t), {}, line))
        free, one, two, kali = queued("t-free", *PAIR.split(",")), queued("t-1"), queued("t-2", "gpu"), queued("t-k", "kali")
        self.assertEqual([waits(t, [free, one]) for t in (free, one)], ["", "waiting for whole lab: t-free queued earlier"])
        self.assertEqual([waits(t, [one, free]) for t in (one, free)], ["", "waiting for lab tools: t-1 queued earlier"])
        self.assertEqual([waits(t, [one, two, kali]) for t in (one, two, kali)], [""] * 3)
        self.assertEqual(resources.claims({"allow_labhand": False, "holds": None}), [])

    def test_third_machine_a_bare_beacon_job_counts_the_same(self):
        def bare(gate=None, **kw):
            more = {"FAKE_BEACON_WAIT_FILE": self.go(gate)} if gate else {}
            return self.cc("beacon", "--cwd", str(self.dir()), "--checklist", str(self.ck), "--no-window", "--allow-labhand",
                           "--no-mast", "--why", "test: a bare job", extra_env=dict(self.ROOM, **more), **kw)
        bare("a")
        j = jobs.resolve()
        b, _ = self.lab(PAIR)
        self.assertEqual(b.data["queued_reason"], f"waiting for lab tools (held by no task, job {j.id})")
        for cmd in (("task", "show", b.id), ("board",), ("resources",)):
            self.assertIn(f"waiting for lab tools (held by no task, job {j.id})", self.cc(*cmd).stdout, cmd)
        p = bare(check=False)                                       # a waiting free task is not overtaken
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn(f"--allow-labhand: waiting for whole lab: {b.id} queued earlier; try again", p.stderr)
        self.release("a")
        self.cc("wait", j.id, "--timeout", "120", "--interval", "0.1", check=False)
        gate = {"FAKE_BEACON_WAIT_FILE": self.go("b")}
        self.assertIn(f"started queued task {b.id}", self.tick(extra_env=dict(self.ROOM, **gate)).stdout)
        p = bare(check=False)
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn(f"--allow-labhand: waiting for whole lab (held by {b.id}, job {b.last_job.id})", p.stderr)
        self.release("b")

    def test_third_machine_holds_changed_while_the_job_starts_give_no_free_mode(self):
        t, p = self.lab("kali", env={"FAKE_HOLD_RACE": "1"}, check=False)
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("this job does not hold windows, ubuntu", p.stderr)
        self.assertEqual(t.status(), "failed_to_start")
        self.assertEqual(jobs.holds_now(t.last_job), [])

    def test_third_machine_check_free(self):
        def look(holds, **lab):
            untrusted.check_free(types.SimpleNamespace(data={"mast_lab": lab} if lab else {}),
                                 types.SimpleNamespace(meta={"holds": holds}))
        hosts = ["kali", "windows", "ubuntu"]
        look(ALL, mode="free", hosts=hosts)
        look([], mode="strict", hosts=hosts)
        look([])
        for bad in (["kali", "ubuntu-desktop", "utm"], ["kali", "windows-desktop"], None):
            with self.assertRaises(untrusted.MastRefused):
                look(bad, mode="free", hosts=hosts)
        with self.assertRaises(untrusted.MastRefused):
            look(ALL, mode="free", hosts=["another"])               # a machine core has no hold for


class TestOldHolds(LabBase):
    """Tasks from before the third machine hold two."""
    def old(self, t):
        t.update(holds=PAIR.split(","))
        return t

    def test_third_machine_a_running_old_task_keeps_its_mode_and_the_network(self):
        a, _ = self.lab(PAIR, "a")
        self.old(self.runs(a)).last_job.update(holds=PAIR.split(","))
        b, _ = self.lab("ubuntu-desktop")
        self.waits(b, "ubuntu-desktop", a)
        self.assertEqual((a.data["holds"], a.last_job.meta["holds"]), (PAIR.split(","),) * 2)
        self.assertEqual(a.data["mast_lab"]["mode"], "free")
        self.assertIn(f"ubuntu-desktop  ({resources.WELL_KNOWN['ubuntu-desktop']})\n  held by {a.id}",
                      self.cc("resources").stdout)
        self.release("a")

    def test_third_machine_a_waiting_old_task_starts_with_its_two_holds(self):
        a, _ = self.lab("kali", "a")
        b, _ = self.lab(PAIR)
        self.assertEqual(b.data["holds"], ALL)                      # asked for now: three; from before: two, and it stays so
        self.old(b)
        self.release("a")
        self.wait_job(a)
        self.assertIn(f"started queued task {b.id}", self.tick(extra_env=self.ROOM).stdout)
        self.assertEqual((b.data["holds"], b.last_job.meta["holds"]), (PAIR.split(","),) * 2)
        self.assertEqual(b.data["mast_lab"]["why"], "this task does not hold ubuntu")


class TestAsked(LabBase):
    def test_third_machine_the_old_request_holds_the_third_by_itself(self):
        t, p = self.lab(PAIR, "a")
        self.assertIn("hold ubuntu-desktop added: kali and windows-desktop ask for free lab mode", p.stdout)
        self.assertIn(f"Mast on: --allow-labhand (lab tools on hostile samples); lab hold {', '.join(ALL)}", p.stdout)
        self.assertEqual((t.data["holds"], t.data["mast_lab"]["mode"]), (ALL, "free"))
        show = self.cc("task", "show", t.id).stdout
        self.assertIn(f"holds {', '.join(ALL)}", show)
        self.assertIn("lab mode: free on kali, windows, ubuntu", show)
        self.release("a")

    def test_third_machine_alone_is_strict_with_the_reason(self):
        for i, (hold, why) in enumerate((("ubuntu-desktop", "kali, windows"), ("kali,ubuntu-desktop", "windows"),
                                         ("kali", "windows, ubuntu"))):
            t, p = self.lab(hold, f"s{i}")
            self.assertNotIn(" added: ", p.stdout)
            self.assertIn(f"; lab hold {hold.replace(',', ', ')}\n", p.stdout)
            self.assertEqual(t.data["holds"], hold.split(","))
            self.assertIn(f"lab mode: strict: this task does not hold {why}", self.cc("task", "show", t.id).stdout)
            self.release(f"s{i}")
            self.wait_job(t)

    def test_third_machine_task_hold_adds_it_too(self):
        t, _ = self.lab("kali")
        self.wait_job(t)
        out = self.cc("task", "hold", t.id, "kali", "windows-desktop").stdout
        self.assertIn(f"task {t.id} holds {', '.join(ALL)} (was kali)", out)
        self.assertIn("hold ubuntu-desktop added: ", out)
        self.assertEqual(t.data["holds"], ALL)
        self.assertNotIn(" added: ", self.cc("task", "hold", t.id, "windows-desktop").stdout)
        self.assertEqual(t.data["holds"], ["windows-desktop"])

    def test_third_machine_is_lab_work(self):
        """Without --allow-labhand: refused with Mast required, as for the other two."""
        t, p = self.task("--hold", "ubuntu-desktop", check=False)
        self.assertEqual((t, p.returncode), (None, 2))
        self.assertIn("Mast is required (lab hold ubuntu-desktop)", p.stderr)


class TestNames(unittest.TestCase):
    def test_third_machine_is_in_every_list(self):
        lab = resources.LAB_MACHINES | {"utm"}
        self.assertIn("ubuntu-desktop", lab)
        self.assertEqual([untrusted.LAB_HOLDS, runner.LAB_HOLDS, set(health.VM_HOLDS)], [lab] * 3)
        self.assertLessEqual(lab, set(resources.WELL_KNOWN))
        self.assertEqual({h[-1] for h in untrusted.HOST_HOLDS.values()}, resources.LAB_MACHINES)

    def test_third_machine_repo_test_needs_its_own_hold(self):
        def args(*holds):
            return untrusted.repo_test_args("ubuntu", (), None, False, True, holds)
        self.assertEqual(args("ubuntu-desktop")["hosts"], ["ubuntu"])
        for holds in (("utm",), ("kali", "windows-desktop")):
            with self.assertRaisesRegex(untrusted.MastRefused, "add --hold ubuntu-desktop"):
                args(*holds)

    def test_third_machine_the_board_gives_the_same_reason(self):
        def row(tid, status, holds, jst="", **more):
            return {"id": tid, "jid": "j-" + tid, "jst": jst, "status": status, "created": 1.0,
                    "meta": dict(more, holds=holds, task=tid) if jst else None, "d": dict(more, holds=holds, created_ts=1.0)}
        got = webruns.queued_reasons([row("t-a", "running", PAIR.split(","), "running"),
                                      row("t-b", "queued", ["ubuntu-desktop"])], {"arbiter": "fifo"}, time.time())
        self.assertEqual(got, {"t-b": "waiting for ubuntu-desktop (held by t-a, job j-t-a)"})
        for a, b, name in (([], ALL, "lab tools"), (ALL, None, "whole lab")):
            got = webruns.queued_reasons([row("t-a", "running", a, "running", allow_labhand=True),
                                          row("t-b", "queued", b, allow_labhand=True)], {"arbiter": "fifo"}, time.time())
            self.assertEqual(got, {"t-b": f"waiting for {name} (held by t-a, job j-t-a)"})


if __name__ == "__main__":
    unittest.main()
