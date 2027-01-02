# -*- coding: utf-8 -*-
"""Store: ends that come late or twice, texts that are too long, and work in a private repository (docs/core/spec/store.md, "Rules of the data",
"Changes")."""
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

NOW = "%Y-%m-%dT%H:%M:%S+00:00"


def room(**config):
    return world.World(config={"queue_round": "off", "boot_hold_min": 0, "boot_start_spacing_s": 0, **config})


def end(w, job, state, **more):
    """The last record of a job's runner, as it lies in the spool after the server was away."""
    return storekit.record(w, job, state=state, ended=time.strftime(NOW, time.gmtime()), **more)


def row(w, job):
    return w.sql(f"SELECT state, ended IS NOT NULL AS over, result FROM jobs WHERE id = '{job}'")[0]


@checks("STORE-19")
def test_the_real_end_of_a_job_called_lost_replaces_it_and_names_both_jobs():
    with room() as w:
        t, _ = w.new("Alpha")
        w.working(t)
        first = w.jobs_of(t)[0]["id"]
        w.reboot()
        w._sign(t, ".waiting").unlink()
        world.until(lambda: w.cc("recover", "--go", code=None) and len(w.jobs_of(t)) == 2, "the task goes on in a new job", 120 + w.slack())
        w.working(t)
        second = next(j["id"] for j in w.jobs_of(t) if j["id"] != first)
        assert row(w, first)["state"] == "lost"
        end(w, first, "done", result={"result": "it was done after all"})
        world.until(lambda: w.tick() and not storekit.waiting(w), "the late end is taken in")
        assert row(w, first) == {"state": "done", "over": True, "result": {"result": "it was done after all"}}
        both = f"SELECT count(*) AS n FROM events WHERE text LIKE '%{first}%' AND text LIKE '%{second}%'"
        assert w.sql(both) == [{"n": 1}]
        assert not row(w, second)["over"], "the late end of the first job ended the second one"


@checks("STORE-20", "STORE-4")
def test_an_end_stands_against_later_ones_which_only_fill_in_a_result():
    with room() as w:
        t, _ = w.new("Alpha")
        w.working(t)
        job = w.jobs_of(t)[0]["id"]
        w.cell.kill(w.jobs()[job]["pid"], signal.SIGKILL)                                  # it writes no end of its own
        end(w, job, "done")
        w.tick()
        at = w.sql(f"SELECT ended FROM jobs WHERE id = '{job}'")
        assert row(w, job)["state"] == "done" and not row(w, job)["result"]
        end(w, job, "failed", result={"result": "the text that was missing"})
        end(w, job, "lost", result={"result": "another text"})
        w.tick()
        assert not storekit.waiting(w)
        assert row(w, job) == {"state": "done", "over": True, "result": {"result": "the text that was missing"}}
        assert w.sql(f"SELECT ended FROM jobs WHERE id = '{job}'") == at


@checks("STORE-8")
def test_a_text_that_is_too_long_is_cut_with_a_mark_or_refused():
    with room(max_parallel=1) as w:
        t, = storekit.waiting_tasks(w, 1)
        w.cc("task", "note", t, "long " * 120 + "the end")
        text = w.sql(f"SELECT text FROM events WHERE task_id = '{t}' ORDER BY id DESC LIMIT 1")[0]["text"]
        assert "long long" in text and len(text) <= 500 and "the end" not in text
        assert text.rstrip().endswith(("…", "...", "]", ")")), f"nothing shows that the text was cut: {text[-40:]!r}"
        first = w.live()[0]["id"]
        before = w.sql(f"SELECT version, now_text FROM jobs WHERE id = '{first}'")
        assert storekit.as_role(w, "factory", f"UPDATE jobs SET now_text = repeat('x', 201) WHERE id = '{first}'")
        assert storekit.as_role(w, "factory", "INSERT INTO events (kind, at, from_role, actor, trust, level, text) "
                                              "VALUES ('system', now(), 'ccbridge', 've', 'ccbridge', 'info', repeat('x', 501))")
        assert w.sql(f"SELECT version, now_text FROM jobs WHERE id = '{first}'") == before


@checks("STORE-18")
def test_a_private_repository_holds_no_open_work_of_others():
    with room(max_parallel=4) as w:
        bo = w.person("bo", slots=2)
        t, _ = w.new("Alpha")
        w.working(t)
        key = w.sql(f"SELECT repo FROM tasks WHERE id = '{t}'")[0]["repo"]
        said = bo.cc("repo", "private", world.REPO, code=None)
        assert said.code and not w.sql(f"SELECT person FROM repos WHERE key = '{key}'")[0]["person"], said
        assert t in said.out + said.err, f"it does not name the task: {said}"
        w.cc("stop", w.jobs_of(t)[0]["id"])
        w.ended(t)
        w.cc("task", "abandon", t, "--why", "not needed")
        bo.cc("repo", "private", world.REPO)
        assert w.sql(f"SELECT person FROM repos WHERE key = '{key}'") == [{"person": "bo"}]
        said = w.cc(*w.words("Beta"), code=None)
        assert said.code and len(w.tasks()) == 1, said


TALKER = '''import json
def emit(**d): print(json.dumps(dict(d, session_id="s1")), flush=True)
emit(type="system", subtype="init", model="sonnet")
emit(type="result", subtype="success", is_error=False, result="word " * (20 * 2 ** 20 // 5), num_turns=1, duration_ms=5, total_cost_usd=0.01)
'''


@differs("STORE-29", "store", "does not say where the whole is")
def test_a_result_of_20_mib_is_cut_and_the_record_says_where_the_whole_is():
    with room() as w:
        w.write(world.REPO + "/talker", f"#!{world.cell.PYTHON}\n{TALKER}")
        w.path(world.REPO + "/talker").chmod(0o700)
        w.cc("run", "--cwd", world.REPO, "--prompt", "talk", "--no-window", "--model", "sonnet", "--model-why", "a stand-in answers",
             env={"CCBRIDGE_CLAUDE": world.REPO + "/talker"})
        world.until(lambda: w.jobs() and not w.live(), "the job has ended")
        job, = w.jobs()
        told = w.sql(f"SELECT state, length(result::text) AS size, result::text AS text FROM jobs WHERE id = '{job}'")[0]
        if told["state"] != "done" or told["size"] > 3 << 20 or "1048576" not in told["text"] and "cut" not in told["text"]:
            raise world.WorldError(f"the job did not end well with a cut result: {told['state']}, {told['size']} characters")
        assert f"/{job}/" in told["text"], f"the record does not say where the whole is: {told['text'][:400]}"
