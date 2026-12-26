# -*- coding: utf-8 -*-
"""The renames' record (`termalias`), the independent review's findings: epoch times, the lower bound of a rename, an
interrupted record, interactive usage and the Log tab, items made in the rename's own second. Hermetic (`AliasBase`)."""
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_termalias import AliasBase  # noqa: E402

from ccbridge import (ext, logread, logs, orch_goals, orch_ideas, ptyhost, termalias, termctx, termdelete,  # noqa: E402
                      termrepos)


def local(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class TestRenameBoardTimes(AliasBase):
    def recorded(self):
        return [os.path.basename(r["new"]) for r in json.loads(termalias.record_path().read_text())["renames"]]

    def zone(self, name):
        os.environ["TZ"] = name
        time.tzset()

    def failing(self, times, error=KeyboardInterrupt):
        """`ptyhost.write_json` that fails the record's first `times` writes."""
        real, left = ptyhost.write_json, [None] * times

        def write(path, doc):
            if str(path).endswith("renames.json") and left:
                left.pop()
                raise error
            return real(path, doc)
        return mock.patch.object(ptyhost, "write_json", write)

    def delete(self, path):
        def mover(p):
            os.rename(p, self.work / f"trashed-{time.time_ns()}")
            return "trash"
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp), "XDG_DATA_HOME": ""}):     # its history: never the real Trash
            termdelete.delete(path, confirm_name=os.path.basename(path), mover=mover)

    # F01
    def test_rename_board_alias_timezone_change(self):
        """The status' epoch time goes before the log line's; the first rename copies a log-only time as epoch seconds."""
        self.addCleanup(time.tzset)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        cut, w = math.floor(time.time()) - 86400, str(self.work)
        self.zone("Asia/Ho_Chi_Minh")
        for tid, at in (("t-1", cut - 9000), ("t-2", cut - 600), ("t-3", cut + 600)):
            self.run_at(tid, w + "/n", created_ts=at)
        self.log(f"{local(cut - 7200)} ok {w}/n -> {w}/first", f"{local(cut + 3)} ok {w}/n -> {w}/second")
        termrepos.status_path().write_text(json.dumps({w + "/second": {
            "state": "renamed", "reason": "", "old_path": w + "/n", "path": w + "/second", "name": "second", "ts": cut}}))
        want = {"first": {"t-1"}, "second": {"t-2"}, "n": {"t-3"}}
        self.assertEqual(self.board(), want)
        self.assertEqual([r[2] for r in termalias.renames()], [cut - 7200, cut])
        self.zone("Europe/Paris")                           # a log-only time shifts, but never past the line after it
        self.assertEqual([r[2] for r in termalias.renames()], [cut, cut])
        self.assertEqual(self.board()["n"], {"t-3"})
        self.zone("Asia/Ho_Chi_Minh")
        self.rename(self.x, "z")                            # the record begins
        self.zone("Europe/Paris")
        self.assertEqual(self.board(), want)
        self.assertEqual(self.recorded(), ["first", "second", "z"])

    # F02
    def test_rename_board_reuse_deleted_repo_keeps_its_runs(self):
        """(Name kept: the runs of the reused path's own task stay; the deleted repo's history is in the Trash.)"""
        self.run_at("t-deleted", self.x)
        self.delete(self.x)
        self.assertEqual(self.new(), self.x)
        self.run_at("t-second", self.x)
        y = self.rename(self.x, "y")
        # Ve's decision: a deleted repo's history moves to the Trash with it; the reused path starts clean
        self.assertEqual(self.board(), {"y": {"t-second"}})
        self.rename(y, "z")                                 # the chain keeps it so
        self.assertEqual(self.board(), {"z": {"t-second"}})

    def test_rename_board_reuse_lower_bound_of_the_next_name(self):
        """What an earlier repo left at the NEW path is not moved on by the next rename; a delete counts without a birth
        time (here: the folder is older than the delete)."""
        y = str(self.work / "y")
        os.mkdir(y)
        self.run_at("t-old-y", y)
        shutil.rmtree(y)
        self.run_at("t-x", self.x)
        self.rename(self.x, "y")
        self.rename(y, "z")
        self.assertEqual(self.board(), {"y": {"t-old-y"}, "z": {"t-x"}})
        now = time.time()
        (self.home / "term" / "delete.log").write_text(
            f"{local(now - 500)} ok /a/n -> /trash/n (pane state: None)\n{local(now - 300)} REFUSED /a/n: busy\n"
            f"{local(now - 400)} finished a dead delete (pid 12) of /a/n (pane state: /k)\n")
        self.assertEqual(termalias._since([(("/a/n/sub",), "/a/n/y", now, None)], 0, False), math.floor(now - 400))

    def test_rename_board_reuse_folder_born_after_a_logged_rename(self):
        """Another folder at the new path now says nothing about a rename that only the log has."""
        w, cut = str(self.work), time.time() - 9000
        os.mkdir(w + "/y")
        self.run_at("t-a", w + "/n", created_ts=cut - 60)
        self.log(f"{local(cut)} ok {w}/n -> {w}/y")
        self.assertEqual(self.board(), {"y": {"t-a"}})

    # F03
    def test_rename_board_alias_usage_under_the_old_path(self):
        """Conversations still in the old path's project folder count for the repo they began in."""
        cut, w = time.time() - 5000, str(self.work)
        d = termctx.project_dir(w + "/n")
        d.mkdir(parents=True)
        for n, at in ((1, cut - 60), (2, cut + 60)):
            row = {"entrypoint": "cli", "cwd": w + "/n", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))}
            rows = [{"type": "summary"}, dict(row, type="user", message={"role": "user", "content": "x"}),
                    dict(row, type="assistant", message={"id": f"m{n}", "role": "assistant", "usage": {
                        "input_tokens": 1000 * n, "output_tokens": 0, "cache_read_input_tokens": 0,
                        "cache_creation_input_tokens": 0}})]
            (d / f"{str(n) * 8}-1111-4111-8111-111111111111.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.run_at("t-1", w + "/n", created_ts=cut - 60)
        self.log(f"{local(cut)} ok {w}/n -> {w}/y")

        def usage():
            return {r["project"]: r["tokens_7d"]["total"] for r in self.runs_json()["repos"]}
        # setUp's placeholder `new-repository` (self.x) is registered and its folder exists: listed, 0 tokens
        self.assertEqual(usage(), {"y": 1000, "new-repository": 0})
        self.run_at("t-2", w + "/n", created_ts=cut + 60)   # a new repo at the old path has its own
        self.assertEqual(usage(), {"y": 1000, "n": 2000, "new-repository": 0})

    # F04
    def test_rename_board_alias_interrupted_record(self):
        self.run_at("t-a", self.x)
        with self.failing(1):                               # Ctrl-C once: written again
            y = self.rename(self.x, "y")
        self.assertEqual((self.board(), self.recorded()), ({"y": {"t-a"}}, ["y"]))
        with self.failing(9):                               # not writable at all: the status has it
            z = self.rename(y, "z")
        self.assertEqual((self.board(), self.recorded()), ({"z": {"t-a"}}, ["y"]))
        with self.failing(1, OSError("disk full")):         # `settle` fails, and the status is overwritten
            v = self.rename(z, "v")
        self.assertEqual((self.board(), self.recorded()), ({"v": {"t-a"}}, ["y", "z", "v"]))
        with self.failing(9, OSError("disk full")):
            u = self.rename(v, "u")
        with mock.patch.object(termrepos, "_refusal", side_effect=["", "", "no"]):      # fails after `settle`
            with self.assertRaises(ValueError):
                self.rename(u, "t")
        self.assertEqual((self.board(), self.recorded()), ({"u": {"t-a"}}, ["y", "z", "v", "u"]))

    # F05
    def test_rename_board_alias_log_tab(self):
        """Each line under the repo it was logged for, also in the day file both repos share; Mast's list too."""
        def index(stream=0):
            return {r["name"]: (r["key"], r["today"]) for r in logread.index()["streams"][stream]["repos"]}

        def page(key):
            return [r["msg"] for r in logread.query("claude", key)["lines"]]

        def log(msg, repo):
            logs.write(msg, repo=repo, by="t", kind="milestone")
            time.sleep(1.1)                                 # a line's time has whole seconds
        self.run_at("t-mast", self.x, mast=True)
        audit = self.runs / "t-mast" / "mast" / "audit"
        audit.mkdir(parents=True)
        (audit / "s.jsonl").write_text("{}\n")
        log("one", self.x)
        y = self.rename(self.x, "y")
        self.assertEqual({n: c for n, (_k, c) in index().items()}, {"y": 1})
        self.assertEqual(list(index(1)), ["y"])
        self.assertEqual(page(logs.repo_key(y)), ["one"])
        self.assertEqual(logs.repo_key(self.x), logs.repo_key(y))       # the id stays: a link from before the rename works
        log("two", y)
        self.assertEqual(self.new(), self.x)
        log("three", self.x)
        self.assertEqual(index(), {"y": (logs.repo_key(y), 2), "new-repository": (logs.repo_key(self.x), 1)})
        self.assertEqual((page(logs.repo_key(y)), page(logs.repo_key(self.x))), (["two", "one"], ["three"]))
        # the cursor passes from one folder to the other (one line a window)
        with mock.patch.multiple(logread, PAGE=1, WINDOW=1):
            first = logread.query("claude", logs.repo_key(y))
            rest = logread.query("claude", logs.repo_key(y), cursor=first["older"])
        self.assertEqual([r["msg"] for r in first["lines"] + rest["lines"]], ["two", "one"])

    # F06
    def test_rename_board_reuse_item_in_the_renames_second(self):
        """Goals and ideas store an exact time: one made right after the rename is the new repo's."""
        time.sleep(1 - time.time() % 1)                     # the start of a second
        orch_ideas.idea_park(self.x, "before")
        self.rename(self.x, "y")
        self.assertEqual(self.new(), self.x)
        orch_ideas.idea_park(self.x, "after")
        goal, _ = orch_goals.goal_new({}, self.x, "g")
        self.assertIsInstance(goal["created_ts"], float)
        doc = json.loads(self.req("/api/eureka.json")[2])
        self.assertEqual({r["text"]: r["project"] for r in doc["ideas"]}, {"before": "y", "after": "new-repository"})
        self.assertEqual([r["project"] for r in doc["goals"]], ["new-repository"])


class TestRenameBoardRound3(AliasBase):
    """The review of the fix round."""

    def conversation(self, path, cwd, at, sid, tokens):
        """An interactive conversation begun in `cwd` at `at`, its transcript in `path`'s project folder."""
        d = termctx.project_dir(path)
        d.mkdir(parents=True, exist_ok=True)
        row = {"entrypoint": "cli", "cwd": cwd, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.", time.gmtime(at))
               + "%03dZ" % (at % 1 * 1000)}
        rows = [dict(row, type="user", message={"role": "user", "content": "x"}),
                dict(row, type="assistant", message={"id": f"m{sid}", "role": "assistant", "usage": {
                    "input_tokens": tokens, "output_tokens": 0, "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0}})]
        (d / f"{str(sid) * 8}-1111-4111-8111-111111111111.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def usage(self):
        return {r["project"]: r["tokens_7d"]["total"] for r in self.runs_json()["repos"]}

    def log_line(self, path, msg, at):
        d = logs.root() / logs.repo_key(path)
        d.mkdir(parents=True, exist_ok=True)
        (d / "repo.json").write_text(json.dumps({"repo": path, "name": os.path.basename(path)}))
        with open(d / f"{time.strftime('%Y-%m-%d', time.localtime(at))}.jsonl", "a") as f:
            f.write(msg + "\n" if len(msg) > logread.LINE_MAX else json.dumps(
                {"at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(at)), "repo": path, "level": "info",
                 "source": "s", "msg": msg, "by": "b"}) + "\n")

    def page(self, path):
        return [r.get("msg", "too long") for r in logread.query("claude", logs.repo_key(path), long=True)["lines"]]

    def noon(self):
        t = list(time.localtime(time.time() - 86400))
        return time.mktime((*t[:3], 12, 0, 0, 0, 0, -1))

    # F11
    def test_rename_board_reuse_name_taken_over_keeps_its_usage(self):
        app = self.rename(self.x, "app")
        c = self.new()
        self.run_at("t-first", app)
        self.run_at("t-second", c)
        now = time.time()
        self.conversation(app, app, now, 1, 1000)
        self.conversation(c, c, now, 2, 5000)
        time.sleep(0.05)
        self.rename(app, "app-old")
        self.rename(c, "app")
        self.assertEqual(self.board(), {"app-old": {"t-first"}, "app": {"t-second"}})
        self.assertEqual(self.usage(), {"app-old": 1000, "app": 5000})

    def test_rename_board_reuse_transcript_without_cwd_or_from_elsewhere(self):
        """Without a `cwd`, or with one no rename touches, the folder's own path decides."""
        cut, w = time.time() - 5000, str(self.work)
        rows = [((w + "/n",), w + "/y", cut, 0.0)]
        where = {w + "/n": "n", w + "/y": "y"}
        for cwd, at, want in ((None, cut - 60, "y"), (None, cut + 60, "n"), ("/elsewhere", cut - 60, "y"),
                              (w + "/n", cut + 60, "n"), (w + "/n/sub", cut + 60, "n")):
            with self.subTest(cwd=cwd, want=want), mock.patch.object(termalias, "_started", lambda f: (at, cwd)):
                self.assertEqual(termalias.project_of(w + "/n", "f", where, rows), want)

    # F12
    def test_rename_board_reuse_delete_logged_late(self):
        """The folder that was renamed existed at its birth: a delete line that reads later was for the one before it."""
        now = time.time()
        if sys.platform.startswith("linux"):                # nothing sets a birth time there
            p = mock.patch.object(termalias, "_statx_born", return_value=now - 3600)
            p.start()
            self.addCleanup(p.stop)
        else:
            os.utime(self.x, (now - 3600, now - 3600))      # macOS moves the birth time back with it
        if abs((termalias._born(self.x)[0] or 0) - (now - 3600)) > 1:
            self.skipTest("cannot set a birth time here")
        self.run_at("t-deleted", self.x, created_ts=now - 7200)
        self.run_at("t-live", self.x, created_ts=now - 1800)
        (self.home / "term" / "delete.log").write_text(
            f"{local(now - 60)} finished a dead delete (pid 12) of {self.x} (pane state: None)\n")
        self.rename(self.x, "y")
        self.assertEqual(self.board(), {"new-repository": {"t-deleted"}, "y": {"t-live"}})

    def test_rename_board_reuse_copy_that_kept_its_times(self):
        """A copy with an old mtime took a deleted repo's path: the delete before the copy bounds it, a later line not."""
        if termalias._statx_born(self.x) is None:
            self.skipTest("needs a birth time that a copy does not take over (Linux)")
        now = time.time()
        os.utime(self.x, (now - 90000, now - 90000))        # as `cp -a` leaves it: made now, old mtime
        self.run_at("t-deleted", self.x, created_ts=now - 7200)
        log = self.home / "term" / "delete.log"
        log.write_text(f"{local(now - 3600)} ok {self.x} -> /trash/x (pane state: None)\n")
        self.rename(self.x, "y")
        self.assertEqual(self.board(), {"new-repository": {"t-deleted"}})
        y, ts = str(self.work / "y"), now + 100
        rows = [((self.x,), y, ts, None)]
        self.assertEqual(termalias._since(rows, 0, False), math.floor(now - 3600))
        with open(log, "a") as f:
            f.write(f"{local(now + 50)} finished a dead delete (pid 12) of {self.x} (pane state: None)\n")
        self.assertEqual(termalias._since(rows, 0, False), math.floor(now - 3600), "logged after the copy was made")
        log.write_text("")
        self.assertAlmostEqual(termalias._since(rows, 0, False), now - 90000, places=3)

    def test_birth_time_of_a_folder(self):
        """Known on Linux too (ext4, btrfs, xfs, tmpfs); an entry made in it later does not change it, a move neither."""
        t0 = time.time()
        d = str(self.work / "born \u00e9")
        os.mkdir(d)
        born = termalias._born(d)[0]
        if born is None:                                    # only when the system's own tool has none either
            if sys.platform.startswith("linux"):
                out = subprocess.run(["stat", "-c", "%W", d], capture_output=True, text=True, check=True).stdout
                self.assertIn(out.strip(), ("0", "-1", "?"), "there is a birth time, not read")
            self.skipTest("this file system keeps no birth time")
        self.assertLess(abs(born - t0), 1)
        time.sleep(0.05)
        os.mkdir(os.path.join(d, "later"))
        self.assertGreater(os.stat(d).st_mtime, born)
        os.rename(d, d + "2")
        self.assertEqual(termalias._born(d + "2"), (born, born))
        os.utime(d + "2", (t0 - 3600, t0 - 3600))           # a copy that kept its times
        made, age = termalias._born(d + "2")
        self.assertAlmostEqual(age, t0 - 3600, places=3)
        self.assertEqual(made, born if sys.platform.startswith("linux") else age)
        with self.assertRaises(OSError):
            termalias._born(d)

    def test_birth_time_as_the_system_tells_it(self):
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux: statx(2); elsewhere Python has st_birthtime")
        for path in (self.x, str(self.work), "/proc"):      # /proc: none
            out = subprocess.run(["stat", "-c", "%W", path], capture_output=True, text=True, check=True).stdout
            with self.subTest(path):
                self.assertEqual(int(termalias._statx_born(path) or 0), max(int(out), 0))
        self.assertIsNone(termalias._statx_born(str(self.work / "missing")))
        with mock.patch.object(termalias.ctypes, "CDLL", return_value=object()):         # a C library without statx
            self.assertIsNone(termalias._statx_born(self.x))
            self.assertEqual(termalias._born(self.x), (None, None))

    # F13
    def test_rename_board_alias_audit_block(self):
        self.assertTrue(ext.status("tokaudit")[0], ext.status("tokaudit")[1])
        from ccbridge_tokaudit import tokaudit_state, tokaudit_tick        # importable once ext loaded it

        def audit(project):
            return next(r["audit"] for r in self.runs_json()["repos"] if r["project"] == project)

        def state(path, ask, started, **more):
            key = tokaudit_state.repo_key(path)
            st = dict(tokaudit_state.load(key, path), **more)
            st["audits"].append({"started": started, "status": "done", "signals": ["s"], "ask_ve": ask})
            tokaudit_state.save(st)
        self.run_at("t-a", self.x)
        t0 = time.time()
        state(self.x, ["one"], t0, auto_off={"ts": t0, "reason": "fruitless"}, note="n1")
        before = audit("new-repository")
        self.assertEqual((before["ask_ve"], before["auto_off"], before["note"]), (1, "fruitless", "n1"))
        time.sleep(0.05)
        y = self.rename(self.x, "y")
        after = audit("y")
        self.assertEqual({**after, "cooldown_left_s": 0}, {**before, "cooldown_left_s": 0})
        self.assertEqual(self.new(), self.x)                # the next repo there begins without one
        self.run_at("t-b", self.x)
        self.assertIsNone(audit("new-repository"))
        state(self.x, ["two", "three"], time.time(), note="n2")
        self.assertEqual([(audit(p)["ask_ve"], audit(p)["auto_off"], audit(p)["note"]) for p in ("new-repository", "y")],
                         [(2, None, "n2"), (1, "fruitless", "n1")])
        state(y, ["four"], time.time(), note="n3")          # it goes on in the state that came with it
        self.assertEqual([audit("y")[k] for k in ("ask_ve", "auto_off", "note")], [2, "fruitless", "n3"])
        lines = "\n".join(tokaudit_tick.status_lines({}))   # `audit status` shows each state file as it is
        self.assertEqual(lines.count("last audit "), 2)

    # F14
    def killed(self, path, name, at):
        """A rename of a process that dies at `at`: "record" = in the record's write, "done" = right after it."""
        code = """if 1:
            import os, signal, sys
            from ccbridge import ptyhost, termrepos
            real = ptyhost.write_json
            def write(p, doc):
                if str(p).endswith("renames.json"):
                    if sys.argv[3] == "done":
                        real(p, doc)
                    os.kill(os.getpid(), signal.SIGKILL)
                return real(p, doc)
            ptyhost.write_json = write
            termrepos.rename(sys.argv[1], sys.argv[2], detach=False)"""
        r = subprocess.run([sys.executable, "-c", code, path, name, at], cwd=Path(__file__).resolve().parent.parent,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, -signal.SIGKILL, r.stderr)

    def test_rename_board_alias_killed_before_the_record(self):
        typed = str(self.work.parent / "W" / os.path.basename(self.x))      # another letter case
        self.run_at("t-a", self.x)
        if os.path.isdir(typed):
            self.run_at("t-typed", typed)
        runs = set(os.listdir(self.home / "tasks")) & {"t-a", "t-typed"}
        self.killed(self.x, "y", "record")
        self.assertFalse(termalias.record_path().exists())
        self.assertEqual(self.board(), {"y": runs})
        self.assertEqual(self.new(), self.x)                # a new repo at the old path does not hide it
        self.run_at("t-b", self.x)
        self.assertEqual(self.board(), {"y": runs, "new-repository": {"t-b"}})
        self.rename(str(self.work / "y"), "z")              # saved with the next rename
        self.assertEqual(self.board(), {"z": runs, "new-repository": {"t-b"}})
        self.assertEqual([os.path.basename(r[1]) for r in termalias.renames()], ["y", "z"])

    def test_rename_board_alias_killed_after_the_record(self):
        self.run_at("t-a", self.x)
        self.killed(self.x, "y", "done")
        self.assertEqual((self.board(), len(termalias.renames())), ({"y": {"t-a"}}, 1))
        self.rename(str(self.work / "y"), "z")
        self.assertEqual((self.board(), len(termalias.renames())), ({"z": {"t-a"}}, 2))

    def test_rename_board_alias_dead_rename_that_never_moved(self):
        self.run_at("t-a", self.x)
        y, ino = str(self.work / "y"), os.stat(self.x).st_ino
        rec = {"state": "renaming", "old_path": self.x, "path": y, "name": "y", "pid": 999999, "at": time.time(),
               "inode": ino, "ts": int(time.time())}
        termrepos.status_path().write_text(json.dumps({self.x: rec}))
        self.assertEqual(self.board(), {"new-repository": {"t-a"}})
        os.mkdir(y)                                         # another folder at the new path
        self.assertEqual(self.board(), {"new-repository": {"t-a"}})
        os.rmdir(y)
        os.rename(self.x, y)
        self.assertEqual(self.board(), {"y": {"t-a"}})
        termrepos.status_path().write_text(json.dumps({self.x: dict(rec, pid=os.getpid())}))    # still at work
        self.assertEqual(self.board(), {"new-repository": {"t-a"}})

    # F15
    def test_rename_board_reuse_log_order_after_a_rename_back(self):
        noon, x, y = self.noon(), self.x, str(self.work / "y")
        for path, msg, at in ((y, "0 an older y", -600), (x, "1 x", 0), (x, "z" * (logread.LINE_MAX + 9), 0), (x, "2 x", 60),
                              (y, "3 y", 600), (x, "4 x again", 1200)):
            self.log_line(path, msg, noon + at)
        termalias.record(x, y, (), noon + 300)
        termalias.record(y, x, (), noon + 900)
        want = ["4 x again", "3 y", "2 x", "1 x"]
        got = self.page(x)
        self.assertEqual([m for m in got if m != "too long"], want)
        self.assertEqual(got.count("too long"), 1)          # the long line shows once
        self.assertEqual(self.page(y), ["0 an older y"])    # before the rename to it: another repo's
        with mock.patch.multiple(logread, PAGE=1, WINDOW=1):   # each part has a cursor of its own, one line a window
            seen, cursor = [], None
            for _ in range(9):
                r = logread.query("claude", logs.repo_key(x), cursor=cursor)
                seen += [row["msg"] for row in r["lines"] if "msg" in row]
                cursor = r["older"]
                if not cursor:
                    break
        self.assertEqual(seen, want)

    def test_rename_board_reuse_log_order_at_a_name_used_before(self):
        noon, x, y = self.noon(), self.x, str(self.work / "y")
        for path, msg, at in ((y, "1 an older y", 0), (x, "2 x", 600), (y, "3 y", 1200)):
            self.log_line(path, msg, noon + at)
        termalias.record(x, y, (), noon + 900)
        self.assertEqual(self.page(y), ["3 y", "2 x", "1 an older y"])

    def test_rename_board_alias_log_tab_two_renames_from_one_path(self):
        """Nobody was at the old path between the two repos: its name is not listed."""
        noon, x = self.noon(), self.x
        self.log_line(x, "one", noon)
        self.log_line(x, "two", noon + 1200)
        w = str(self.work)
        termalias.record_path().write_text(json.dumps({"renames": [
            {"old": x, "new": w + "/a", "ts": noon + 300, "aliases": [], "since": noon - 60},
            {"old": x, "new": w + "/b", "ts": noon + 1500, "aliases": [], "since": noon + 900}]}))
        os.rename(x, w + "/b")
        self.assertEqual({r["name"] for r in logread.index()["streams"][0]["repos"]}, {"a", "b"})
        self.assertEqual((self.page(w + "/a"), self.page(w + "/b")), (["one"], ["two"]))

    # F16
    def test_rename_board_alias_eureka_items_under_another_spelling(self):
        typed = str(self.work.parent / "W" / os.path.basename(self.x))
        if not os.path.isdir(typed):
            self.skipTest("case-sensitive volume")
        orch_goals.goal_new({}, self.x, "exact")
        orch_goals.goal_new({}, typed, "typed")
        orch_ideas.idea_park(typed, "typed idea")
        time.sleep(0.05)
        self.rename(self.x, "y")
        doc = json.loads(self.req("/api/eureka.json")[2])
        self.assertEqual([r["project"] for r in doc["goals"] + doc["ideas"]], ["y"] * 3)

    def test_rename_board_alias_unreadable_store_never_stops_a_rename(self):
        self.run_at("t-a", self.x)
        with mock.patch.object(ext.tokaudit(), "all_states", side_effect=RuntimeError("bad")):
            self.rename(self.x, "y")
        self.assertEqual(self.board(), {"y": {"t-a"}})


if __name__ == "__main__":
    unittest.main()
