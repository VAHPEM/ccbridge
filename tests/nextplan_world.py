# -*- coding: utf-8 -*-
"""The small world of the `test_nextplan_*` files: a temporary home with the store off and on, fake panes, plans whose ledger
is a graph.json, goals. No real pane, board or plan."""
import contextlib
import json
import os
import time

import pytest
from store_both import BOTH, setting

from ccbridge import config, eureka_store, orch_base, orch_comm, orch_ident, orch_nextplan, orch_owner, proctree, store_door_switch, tasks

ME, OTHER, THIRD = "repoA/p1", "repoA/p2", "repoA/p3"
HOUR = 3600.0


def iso(ago):
    return time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime(time.time() - ago))


class World:
    def __init__(self, tmp, mp):
        self.tmp, self.mp, self.cfg = tmp, mp, config.load()
        self.repo = os.path.realpath(str(tmp / "repoA"))
        self.hosts = {ME: True, OTHER: True, THIRD: True}
        self.merging, self.waits, self.ages, self.n = set(), [], {}, 0
        mp.setattr(orch_owner, "pane_hosts", lambda: dict(self.hosts))
        mp.setattr(orch_owner, "plan_activity", lambda t: self.ages.get(t.id, time.time()))
        mp.setattr("ccbridge.orch_merge.merge_pending", lambda: set(self.merging))
        mp.setattr("ccbridge.orch_board.usage_waits", lambda cfg, every=None: list(self.waits))
        self.be(ME)

    def be(self, who):
        """Every command from now on is run by `who`."""
        src = "pane" if "/" in who else "unknown" if who == orch_ident.UNKNOWN else "as"
        self.mp.setattr(orch_ident, "whoami", lambda: (who, self.repo if src == "pane" else None, src))

    def plan(self, title, owner=OTHER, *args, **more):
        """`_plan`. Another person's is made by the core: at the store's door nobody but they themselves can make one."""
        with store_door_switch.core_thread() if ":" in owner else contextlib.nullcontext():
            return self._plan(title, owner, *args, **more)

    def _plan(self, title, owner, steps=("todo",), quiet=2 * HOUR, repo="repoA", questions=(), **data):
        """An open plan whose ledger has `steps` (statuses of P1, P2, ...); `quiet`: seconds since anything of it changed."""
        self.n += 1
        r, run = str(self.tmp / repo), self.tmp / "runs" / f"run{self.n}"
        p = tasks.new_task(title, mode="plan", repo=r, workdir=r, owner=owner, beacon_run=str(run))
        run.mkdir(parents=True)
        (run / "graph.json").write_text(json.dumps({
            "nodes": [{"id": f"P{i}", "kind": "problem", "status": s, "title": f"step {i}"} for i, s in enumerate(steps, 1)],
            "questions": [{"id": i, "node": n, "question": "which?"} for i, n in enumerate(questions)], "events": []}))
        p.update(**{"status": "active", **data})
        self.quiet(p, quiet)
        return p

    def task(self, title, plan, status="done", quiet=2 * HOUR, **data):
        t = tasks.new_task(title, repo=plan.data["repo"], plan=plan.id, owner=plan.data.get("owner"))
        t.update(**{"status": status, **data})
        self.quiet(t, quiet)
        return t

    def quiet(self, t, ago):
        """Nothing of `t` changed for `ago` seconds."""
        self.ages[t.id] = time.time() - ago

    def goal(self, title, state="locked", ago=HOUR, repo="repoA", **more):
        gid = eureka_store.next_id("goal")
        eureka_store.create_goal(dict({
            "id": gid, "repo": str(self.tmp / repo), "title": title, "state": state, "created": iso(ago + 60),
            "created_ts": time.time() - ago - 60, "locked_at": iso(ago), "approved_by": "ve", "approval_words": "ok",
            "brief_sha256": None, "supersedes": None, "superseded_by": None, "notes": 0, "exit": "build"}, **more))
        return gid

    def choose(self, me=ME):
        return orch_nextplan.choose(self.cfg, me, self.repo)

    def ids(self, me=ME):
        return [c["id"] for c in self.choose(me)[0]]

    def why(self, x, me=ME):
        """Why `x` (a plan or a goal's id) was left out."""
        return {c["id"]: c["why"] for c in self.choose(me)[1]}[getattr(x, "id", x)]


@pytest.fixture(params=BOTH)
def w(request, tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * HOUR)
    for r in ("repoA", "repoB"):
        (tmp_path / r).mkdir()
    orch_ident.forget()
    with setting(request.param, tmp_path / "ccb"):
        yield World(tmp_path, monkeypatch)
    orch_ident.forget()


def seen(who, ago=0.0):
    orch_comm._update_status(who, last_seen=time.time() - ago)
