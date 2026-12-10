# -*- coding: utf-8 -*-
"""Owners, next actions and orphan plans made visible, read-only (README "Orphan plans and adopt"): `orch list`
(`orch_aware`: a plan without an `owner` key under its derived owner, `orphaned` per identity, the `orphan plans`
block, `--json`), runs.json (`webruns`: `owner`, `next`, `orphan` per plan) and the run board (plan row and page,
escaped, listed in `shownNow`). Hermetic: scratch CCBRIDGE_HOME; the board through the fake-DOM harness."""
import json
import os
import shutil
import time
import unittest

import pytest

from ccbridge import cli, orch_aware, orch_base, orch_comm, orch_ident, orch_owner, proctree, tasks, webruns

H = 3600.0
NAME = "t1210-090000-legacy-plan"
BAD = '<script>alert(1)</script> & "go"'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {})
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    monkeypatch.setattr(orch_owner, "boot_ts", lambda: time.time() - 10 * H)
    orch_ident.forget()
    webruns.forget_plan_views()
    (tmp_path / "shop").mkdir()
    yield tmp_path
    orch_ident.forget()
    webruns.forget_plan_views()


def run(capsys, *argv):
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, out, err


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def setup(home):
    """A legacy plan (no `owner` key; decisions.md last written from pane shop:3, 5 h ago, its host gone: orphaned)
    with a next action holding markup; a live owned plan of app:alpha; app:gone's plan, silent 3 h: orphaned."""
    repo = str(home / "shop")
    now = time.time()
    orch_comm._update_status("app:alpha", last_seen=now - 60)
    orch_comm._update_status("app:gone", last_seen=now - 3 * H)
    legacy = tasks.new_task("legacy plan", task_id=NAME, mode="plan", repo=repo, workdir=repo, status="active")
    legacy.update(lambda d: d.pop("owner", None))
    legacy.update(next={"text": BAD, "by": "shop/p3", "ts": iso(now - 5 * H)})
    legacy.p("decisions.md").write_text(f"# Decisions\n\n## {iso(now - 5 * H)} · continue\npane=shop:3; x\n",
                                        encoding="utf-8")
    old = now - 5 * H
    os.utime(legacy.p("decisions.md"), (old, old))
    live = tasks.new_task("alpha plan", mode="plan", repo=repo, workdir=repo, status="active", owner="app:alpha")
    gone = tasks.new_task("gone plan", mode="plan", repo=repo, workdir=repo, status="active", owner="app:gone")
    gone.update(next={"text": "merge W3 then report", "by": "app:gone", "ts": iso(now - 3 * H)})
    task = tasks.new_task("legacy plan's task", repo=repo, plan=NAME)
    task.update(lambda d: d.pop("owner", None))
    return legacy, live, gone, task


# --------------------------------------------------------------------------------------------- orch list
def test_next_action_view_orch_legacy_plan_under_derived_owner(home):
    legacy, live, gone, task = setup(home)
    assert "owner" not in legacy.data
    got = {e["identity"]: e for e in orch_aware.gather()}
    e = got["shop/p3"]                                  # derived from decisions.md's pane= line
    assert [p["id"] for p in e["plans"]] == [NAME] and [t["id"] for t in e["tasks"]] == [task.id]
    p = e["plans"][0]
    assert (p["owner"], p["owner_source"], p["next"]) == ("shop/p3", "decisions.md pane= line", BAD)
    assert [p["id"] for p in got["app:alpha"]["plans"]] == [live.id] and got["app:alpha"]["orphaned"] == []
    assert got["app:alpha"]["plans"][0]["orphan"] is False and got["app:alpha"]["plans"][0]["next"] is None


def test_next_action_view_orch_orphaned_per_identity_and_block(home):
    legacy, live, gone, _ = setup(home)
    now = time.time()
    entries = orch_aware.gather(now)
    got = {e["identity"]: e for e in entries}
    assert got["shop/p3"]["orphaned"] == [NAME] and got["app:gone"]["orphaned"] == [gone.id]
    text = orch_aware.text(entries, me="app:alpha", now=now)
    lines = text.splitlines()
    assert lines[0].startswith("orphan plans") and 'ccbridge plan adopt <id> --why "..."' in lines[0]
    block = lines[1:3]
    assert any(ln.startswith(f'  {NAME} "legacy plan" repo shop, owner shop/p3, last seen 5h00m ago; next: "<script>')
               for ln in block), block
    assert any(f'{gone.id} "gone plan" repo shop, owner app:gone, last seen 3h00m ago; next: "merge W3 then report"'
               in ln for ln in block), block
    assert live.id not in "\n".join(block)
    assert f"  orphaned: {gone.id}" in text and f'  next ({gone.id}): "merge W3 then report"' in text


def test_next_action_view_orch_json(home, capsys):
    legacy, live, gone, _ = setup(home)
    code, out, err = run(capsys, "--as", "app:alpha", "orch", "list", "--json")
    assert code == 0, err
    got = {e["identity"]: e for e in json.loads(out)}
    assert got["shop/p3"]["orphaned"] == [NAME] and got["app:gone"]["orphaned"] == [gone.id]
    p = got["shop/p3"]["plans"][0]
    assert p["owner"] == "shop/p3" and p["next"] == BAD and p["repo"] == str(home / "shop")
    assert p["orphan"]["last_seen"] and "host gone" in p["orphan"]["why"]
    assert got["app:alpha"]["plans"][0]["orphan"] is False
    code, out, _ = run(capsys, "--as", "app:alpha", "orch", "list")
    assert code == 0 and out.startswith("orphan plans") and f"{gone.id} \"gone plan\"" in out


def test_next_action_view_orch_no_orphans_no_block(home):
    repo = str(home / "shop")
    orch_comm._update_status("app:alpha", last_seen=time.time() - 60)
    tasks.new_task("alpha plan", mode="plan", repo=repo, status="active", owner="app:alpha")
    text = orch_aware.text(orch_aware.gather())
    assert "orphan plans" not in text and text.startswith("app:alpha:")


# --------------------------------------------------------------------------------------------- runs.json
def plans_of(home):
    doc = webruns.runs_doc(str(home / "runs"))
    return {r["id"]: r for r in doc["runs"]}


def test_next_action_view_runs_carry_owner_next_orphan(home):
    legacy, live, gone, task = setup(home)
    legacy.update(next={"text": "line one\nline\x1b[31m two‮", "by": "shop/p3", "ts": iso(time.time())})
    runs = plans_of(home)
    a, b, c = runs[NAME], runs[live.id], runs[gone.id]
    assert (a["owner"], a["next"], a["orphan"]) == ("shop/p3", "line one line[31m two", True)    # one line, as data
    assert (b["owner"], b["next"], b["orphan"]) == ("app:alpha", None, False)
    assert (c["owner"], c["next"], c["orphan"]) == ("app:gone", "merge W3 then report", True)
    assert not {"owner", "next", "orphan"} & set(runs[task.id])                            # plans only
    assert json.loads(json.dumps(runs[NAME]))["next"] == a["next"]


def test_next_action_view_runs_orphans_once_per_ttl(home, monkeypatch):
    setup(home)
    calls, real = [], orch_owner.orphans
    monkeypatch.setattr(orch_owner, "orphans", lambda cfg, repo=None, now=None: calls.append(1) or real(cfg, repo, now))
    t0 = time.perf_counter()
    for _ in range(5):
        assert plans_of(home)[NAME]["orphan"] is True
    per_build = (time.perf_counter() - t0) / 5
    assert len(calls) == 1                                          # once per PLAN_TTL, never per poll or per plan
    webruns.forget_plan_views()
    t0 = time.perf_counter()
    plans_of(home)
    print(f"build with the orphan check: {time.perf_counter() - t0:.4f} s; cached builds {per_build:.4f} s each")
    assert len(calls) == 2


def test_next_action_view_runs_next_fresh_each_build_and_check_failure_safe(home, monkeypatch):
    legacy, live, gone, _ = setup(home)
    assert plans_of(home)[live.id]["next"] is None
    live.update(next={"text": "now this", "by": "app:alpha", "ts": iso(time.time())})
    assert plans_of(home)[live.id]["next"] == "now this"            # next: read every build, not cached
    webruns.forget_plan_views()

    def boom(*a, **k):
        raise OSError("ps failed")
    monkeypatch.setattr(orch_owner, "orphans", boom)
    runs = plans_of(home)                                           # the board still builds
    assert runs[NAME]["orphan"] is False and runs[NAME]["owner"] == "shop/p3"


def test_next_action_view_runs_read_only_no_new_post(home):
    from ccbridge import graphserver
    src = open(graphserver.__file__, encoding="utf-8").read() + open(webruns.__file__, encoding="utf-8").read()
    assert "adopt" not in src.replace("adopts", "")                 # no endpoint adopts; the board only shows the hint


# --------------------------------------------------------------------------------------------- the board
try:
    from test_web_board import NODE, PLAN, PLAN_URL, app       # noqa: E402
except ImportError:                                            # pragma: no cover
    NODE = None

BOARD_JS = """
  const runs = H.fixture("runs.json");
  const plan = runs.runs.find((x) => x.id === %(plan)s);
  Object.assign(plan, {owner: "shop/p3", next: %(bad)s, orphan: true});
  const routes = {"/api/runs.json": {status: 200, body: runs},
    ["/api/run/" + %(plan)s + ".json"]: {status: 200, body: H.fixture("plan_graph.json")}};
"""


def board(body, hash_):
    return app(BOARD_JS % {"plan": json.dumps(PLAN), "bad": json.dumps(BAD + " " + "x" * 200)}
               + "const t = await H.boot({routes, hash: %s});\n" % json.dumps(hash_) + body)


@unittest.skipIf(NODE is None, "node not installed")
def test_next_action_view_board_plan_page_shows_owner_next_orphan():
    out = board("""
      const page = t.$("page");
      const ob = page.findAll((e) => e.getAttribute && e.getAttribute("data-k") === "owner")[0];
      const scripts = page.findAll((e) => e.tagName === "SCRIPT").length;
      return {box: txt(ob), chip: txt(cls(ob, "orphan")[0]), next: txt(cls(ob, "next")[0]), scripts,
              adopt: txt(cls(ob, "adopt")[0])};
    """, PLAN_URL)
    assert "shop/p3" in out["box"] and out["chip"] == "orphan" and out["scripts"] == 0
    assert out["next"].startswith(BAD)                              # as text: the markup is shown, never parsed
    assert out["adopt"].endswith(f'ccbridge plan adopt {PLAN} --why "..."')


@unittest.skipIf(NODE is None, "node not installed")
def test_next_action_view_board_repo_row_clipped_escaped():
    out = board("""
      const row = cls(t.$("page"), "row").find((a) => a.getAttribute("href") === %s);
      const n = cls(row, "next")[0];
      return {sub: txt(cls(row, "sub")[0]), next: txt(n), title: n.getAttribute("title"), chip: txt(cls(row, "orphan")[0]),
              chipTitle: cls(row, "orphan")[0].getAttribute("title"), buttons: row.findAll((e) => e.tagName === "BUTTON").map((b) => b.textContent)};
    """ % json.dumps(PLAN_URL), "#/r/ccbridge")
    assert "owner shop/p3" in out["sub"] and out["chip"] == "orphan" and not [b for b in out["buttons"] if "adopt" in b.lower()]
    assert out["next"].startswith(" · next: " + BAD) and out["next"].endswith("…") and len(out["next"]) == 9 + 120
    assert out["title"].startswith(BAD) and out["chipTitle"] == f'ccbridge plan adopt {PLAN} --why "..."'


@unittest.skipIf(NODE is None, "node not installed")
def test_next_action_view_board_delta_not_stale_and_in_shownNow():
    out = board("""
      const before = txt(cls(t.$("page"), "next")[0]);
      Object.assign(plan, {next: "adopted, now W4", orphan: false, owner: "shop/p2"});
      await t.timers.fire(); await t.settle();
      const page = t.$("page");
      return {before, after: txt(cls(page, "next")[0]), chips: cls(page, "orphan").length, box: txt(cls(page, "owner")[0]),
              paths: t.srv.log.slice(-3)};
    """, PLAN_URL)
    assert out["before"].startswith(BAD) and out["after"] == "adopted, now W4"
    assert out["chips"] == 0 and "shop/p2" in out["box"]
    import test_web_board
    src = test_web_board.read("board_parts.js")
    body = src[src.index("function shownNow"):src.index("Object.assign(A, { shownNow")]
    assert "x.owner, x.next, x.orphan" in body
