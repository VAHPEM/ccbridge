# -*- coding: utf-8 -*-
"""What asking for jobs costs (docs/design/STORE.md 5, step 6a). Config `store` on: a round of the board, of `tick`, of the watch and of the quiet
repos asks the same number of questions with 5,000 old jobs as with none. Off, the default: jobs are the files they were, nothing of the store
is asked and its client is not imported. And nobody but `jobs.py` reads a job's record from its files, but for `boardrows.py`, which the board's pages ask."""
import json
import os
import re
import subprocess
import sys
import time

import pytest

import ownclock
import store_cluster
from test_store_jobs_rows import child, clean  # noqa: F401  (`clean` is a fixture)
from test_store_tasks_core import on  # noqa: F401  (a fixture)
from test_store_tasks_off import asked, poll  # noqa: F401  (`asked` is a fixture)

from ccbridge import cli, cli_watch, config, jobs, jobtokens, otlp_usage, overview_feed, repoid, resources, store, store_jobs, store_tasks, tasks, termidle, traceon, watch_round
from ccbridge.macos import keepawake

OLD = """INSERT INTO jobs (id, task_id, kind, state, wants, host, cwd, spool_key, doc, result, person, created, claimed, ended)
SELECT '20250101-' || lpad(i::text, 6, '0') || '-old', CASE WHEN i %% 10 = 0 THEN %s END, 'beacon', 'done', '{}', 'h', '/w/' || i, '\\x00',
 jsonb_build_object('id', 'x', 'kind', 'beacon', 'title', 'old ' || i, 'beacon_run', '/runs/' || i, 'cwd', '/w/' || i, 'filler', repeat('x', 3000)),
 '{"status": "done"}', 've', now() - interval '60 days', now() - interval '60 days', now() - interval '59 days' FROM generate_series(1, %s) i"""


@pytest.fixture
def world(on, asked, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr("ccbridge.cli_board.orchestrator.refuse_inside_worker", lambda: None)
    monkeypatch.setattr(store_tasks, "LOOK", 60)            # a slow machine: counted, not timed
    monkeypatch.setattr(store_jobs, "LOOK", 60)
    monkeypatch.setattr(repoid, "FRESH", 1e12)              # else the 5 s of its look at the repositories may end inside a round
    monkeypatch.setattr(termidle, "running_panes", lambda: [])
    p = tasks.new_task("the plan", mode="plan")
    t = tasks.new_task("one", mode="beacon", repo=str(tmp_path), plan=p.id)
    j = jobs.new_job("work", "beacon", cwd=str(tmp_path / "tree"), task=t.id, holds=["card"])
    c = child(on, j, "time.sleep(300)")
    j.p("runner.pid").write_text(f"{c.pid}\n")
    j.update(status="running", runner_pid=c.pid)
    t.add_job(j)
    t.update(status="active")
    old = tasks.new_task("old", mode="beacon", repo=str(tmp_path))
    old.update(status="done")
    yield {"db": on, "job": j, "old": old, "tmp": tmp_path}
    c.kill()
    c.wait()


def watch_once(_asked):
    said = []
    _asked.clear()
    cli_watch.watch(config.load(), window=False, rounds=1, out=said.append, sleep=lambda s: None)
    return len(_asked)


def tick(asked):  # noqa: F811
    asked.clear()
    assert cli.main(["tick", "--wait", "0", "--no-window"]) == 3        # a job runs
    return len(asked)


def looks(fn):
    def ask(_asked):
        _asked.clear()
        with watch_round.one():
            fn()
        return len(_asked)
    return ask


ROUNDS = {"board": lambda a: poll(a, "board")[0], "tick": tick, "watch": watch_once,
          "quiet repos": looks(termidle.Work), "slots": looks(jobs.active_jobs), "holds": looks(resources.holders),
          "sleep": looks(keepawake.busy), "queue order": looks(lambda: resources.owner_last_starts({t.id: t.data for t in tasks.all_tasks()})),
          "news": looks(lambda: overview_feed.job_events(time.time() - 3600, set()))}


@pytest.mark.parametrize("who", ROUNDS)
def test_store_jobs_read_a_round_costs_the_same_with_5000_old_jobs(world, asked, who):  # noqa: F811
    ask = ROUNDS[who]
    ask(asked)
    n = ask(asked)
    first = [" ".join(q.split())[:160] for q in asked]
    world["db"].admin(OLD, (world["old"].id, 5000))
    ask(asked)
    begun = ownclock.now()              # its own work and waits, not the machine's load
    again = ask(asked)
    took = ownclock.now() - begun
    print(f"POLL {who}: {n} questions, with 5,000 old jobs {again}, {took * 1000:.0f} ms")
    assert again == n <= 60, [q for q in map(lambda q: " ".join(q.split())[:160], asked) if q not in first or first.remove(q)]
    assert jobs.active_jobs()[0].id == world["job"].id and took < 10


def test_store_jobs_read_the_boards_links_and_sums(world, asked, monkeypatch):  # noqa: F811
    """What a run of the board gets from its jobs: one look for all; a server that is away costs the page nothing but these two."""
    t = tasks.new_task("two", mode="beacon", repo=str(world["tmp"]))
    js = [jobs.new_job(f"job {i}", "beacon", cwd=str(world["tmp"] / f"w{i}"), task=t.id) for i in range(12)]
    for j in js:
        j.end("done", {"usage": {jobtokens.FIELDS[0]: 5}})
        t.add_job(j)
    js[0].update(traced="yes")
    cfg = {"metrics_otlp_url": "http://127.0.0.1:1", "traces_page_url": "http://x/project/p"}
    monkeypatch.setattr(otlp_usage.live, "read", lambda url, ids: {i: otlp_usage._none() for i in ids})
    run = {"id": "r", "kind": "task"}
    rows = [(run, None, {"id": t.id, "d": t.data, "jid": world["job"].id})]
    states = {world["job"].id: ({"metrics_instance": "i"}, "running")}
    asked.clear()
    traceon.annotate(cfg, rows, states, jobs.ACTIVE, str(config.jobs_dir()))
    assert run["trace"].startswith("http://x/project/p/traces/") and run["live"]["total"] == 60
    assert len(asked) <= 5
    for k in ("trace", "live"):
        run.pop(k)

    def away(*a, **k):
        raise store.Down("the store does not answer")
    monkeypatch.setattr(store_tasks, "rows", away)
    traceon.annotate(cfg, rows, states, jobs.ACTIVE, str(config.jobs_dir()))
    assert "trace" not in run


def test_store_jobs_read_all_of_5000_in_a_few_answers(world, asked):  # noqa: F811
    world["db"].admin(OLD, (world["old"].id, 5000))
    asked.clear()
    assert sum(j.meta["title"].startswith("old") for j in jobs.all_jobs()) == 5000
    assert len(asked) <= 5 + 5001 // store_jobs.MANY + 1


FLOW = """
import sys
from ccbridge import cli, jobs, orch_base, store, store_jobs, store_tasks, tasks
for m in [m for n, m in sys.modules.items() if n.startswith("ccbridge") and hasattr(m, "refuse_inside_worker")]:
    m.refuse_inside_worker = lambda *a: None                # this test may run below a job's runner
def never(*a, **k):
    raise AssertionError("the store was asked")
for mod, names in ((store, ("Writer", "open_connection", "client", "place")), (store_tasks, ("transaction", "rows")), (store_jobs, ("create", "every", "live", "_get"))):
    for n in names:
        setattr(mod, n, never)
j = jobs.new_job("one", "claude", cwd=sys.argv[1], holds=["card"])
assert j.own() and j.known and jobs.active_jobs() == [j] or [x.id for x in jobs.active_jobs()] == [j.id]
j.update(status="running", a=1)
j.child_pid = 4194000
j.ask_stop()
assert j.stop_asked and j.child_pid == 4194000 and j.touched
j.end("done", {"status": "done"}, exit_code=0)
assert jobs.where("title", "one")[0].result == {"status": "done"} and jobs.recorded_live() == []
assert cli.main(["board"]) == 0 and cli.main(["list"]) == 0
print("CLIENT", sorted(m for m in sys.modules if m.startswith("psycopg")))
"""


def test_store_jobs_read_off_is_the_files_and_no_client(tmp_path):
    home = tmp_path / "h"
    home.mkdir(mode=0o700)
    env = dict(os.environ, CCBRIDGE_HOME=str(home), PYTHONPATH=os.pathsep.join([store_cluster.ROOT, store_cluster.client()]))
    env.pop("CCBRIDGE_TEST_STORE", None)
    r = subprocess.run([sys.executable, "-c", FLOW, str(tmp_path)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "CLIENT []" in r.stdout            # it could have been imported: it is on the path
    d, = (home / "jobs").iterdir()
    assert sorted(f.name for f in d.iterdir()) == ["child.pid", "meta.json", "meta.lock", "result.json", "stop.requested"]
    m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    assert (m["status"], m["a"], m["holds"], m["exit_code"]) == ("done", 1, ["card"], 0) and {x.name for x in (home / "store").glob("*")} <= {"freeze.lock"} and not (home / "spool").exists()


BOTH = {"jobs", "boardrows", "termback", "termforget", "termidle", "termpoll", "otlp_usage", "tracetree", "jobfind", "tasks", "usage_people"}      # they ask `tasks.on()` first


def test_store_jobs_read_nobody_else_reads_a_jobs_record_from_its_files():
    found, src = {}, config.repo_root() / "ccbridge"
    for p in sorted([*src.glob("*.py"), *src.glob("macos/*.py")]):
        code = re.sub(r'""".*?"""', "", p.read_text(encoding="utf-8"), flags=re.S)
        for ln in code.splitlines():
            ln = re.sub(r"\s#.*", "", ln)
            if re.search(r"[\"'/](meta\.json|stop\.requested|child\.pid|meta\.lock)[\"']", ln) or \
                    re.search(r"(\.p\(|jobs_dir|jid|folder|jobs/).*result\.json[\"']", ln):
                found.setdefault(p.relative_to(src).with_suffix("").as_posix(), []).append(ln.strip())
    names = {"helper_quiet", "overview_feed", "jobbrake", "store_export"}   # files whose times they look at; the brake's request without a server; the old layout `store export` writes
    assert set(found) - BOTH - names == set(), found
    for stem in BOTH & set(found) - {"jobs"}:
        assert "tasks.on()" in (src / f"{stem}.py").read_text(encoding="utf-8") or stem == "tasks"


def test_store_jobs_read_lost_jobs_cost_no_question_each(world, asked):  # noqa: F811
    """Rows that run on without a runner (bare jobs nobody recovers) are asked about together; and a lost job's usage asks once who came after it."""
    def more(n):
        for _ in range(n):
            more.n += 1
            j = jobs.new_job(f"gone {more.n}", "claude", cwd=str(world["tmp"] / f"g{more.n}"), session_id="s1")
            j.p("runner.pid").write_text("4194000\n")
            j.update(status="running", created_ts=0)
        return j
    more.n = 0

    def round_():
        asked.clear()
        with watch_round.one():
            assert [j.id for j in jobs.active_jobs()] == [world["job"].id]
            jobs.active_jobs()
        return len(asked)
    j = more(2)
    round_()
    few = round_()
    asked.clear()
    jobtokens.measure(j, j.meta)
    usage = len(asked)
    more(20)
    round_()
    again = round_()
    asked.clear()
    jobtokens.measure(j, j.meta)
    print(f"LOST: a round with 2 lost jobs {few} questions, with 22 {again}; usage {usage}, then {len(asked)}")
    assert again == few and len(asked) == usage <= 4
