# -*- coding: utf-8 -*-
"""Door: who is served, and who may change what (docs/core/spec/door.md, "Greeting", "Rights", "Who may do what")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doorkit  # noqa: E402
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

WHO = "SELECT person, actor, from_role, trust FROM events WHERE text = '{}'"


def text(answer):
    return answer["got"]["error"]["text"]


def ended(w, title="Alpha"):
    t, _ = w.new(title)
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


@checks("DOOR-6", "DOOR-24")
def test_the_account_says_who_calls_and_no_word_of_the_caller_does():
    with doorkit.room() as w:
        doorkit.second(w)
        g = doorkit.greeting(w, person="ve", **{"as": "ve"})
        with doorkit.is_now(w, "bo"):
            assert doorkit.talk(w, {"say": g})[0]["got"]["person"] == "bo"
            w.cc("log", "--kind", "decision", "a line of bo")
        w.cc("log", "--kind", "decision", "a line of ve")
        for person in ("bo", "ve"):
            row, = w.sql(WHO.format(f"a line of {person}"))
            assert row["person"] == person and row["trust"] != "ccbridge" and row["from_role"] != "ccbridge", row


@checks("DOOR-7")
def test_nobody_and_who_has_left_get_one_sentence_and_no_service():
    with doorkit.room() as w:
        doorkit.second(w)
        t, n = ended(w), w.sql("SELECT count(*) AS n FROM events")
        g = doorkit.greeting(w)

        def refused():
            said = doorkit.talk(w, {"say": g}, {"hear": 5})
            assert doorkit.ME in text(said[0]) and "closed" in said[1], said
            r = w.cc("rename", t, "Stolen", code=None)
            assert r.code and r.err.strip()
        with doorkit.is_now(w, None):
            refused()
        w.sql("UPDATE people SET state = 'left', slots = 0 WHERE id = 'bo'")
        with doorkit.is_now(w, "bo"):
            refused()
        assert w.tasks()[t]["title"] == "Alpha" and w.sql("SELECT count(*) AS n FROM events") == n


@differs("DOOR-8", "door", "still served")
def test_an_open_line_ends_when_its_person_has_left():
    with doorkit.room() as w:
        doorkit.second(w)
        with doorkit.is_now(w, "bo"):
            line = doorkit.begin(w, {"say": doorkit.greeting(w)}, {"sign": world.TOP + "/open"}, {"until": world.TOP + "/left"}, {"say": {"saved": "1"}}, {"hear": 5})
            world.until(lambda: w.path(world.TOP + "/open").exists(), "the line is open")
            w.sql("UPDATE people SET state = 'left', slots = 0 WHERE id = 'bo'")
            w.write(world.TOP + "/left", "")
            said = doorkit.answers(line)
        assert "error" in said[1].get("got", {}) and "closed" in said[2], f"who has left is still served: {said}"


@differs("DOOR-17", "door", "for another person's change")
def test_whether_a_change_was_saved_is_told_only_to_its_person():
    with doorkit.room() as w:
        doorkit.second(w)
        t = ended(w)
        with doorkit.relay(w) as seen:
            w.cc("rename", t, "Beta")
            change = doorkit.saved_ids(seen())[-1]
        ask = [{"say": doorkit.greeting(w)}, {"say": {"saved": change}}]
        assert doorkit.talk(w, *ask)[1]["got"]["v"] is True, "one's own change is not known"
        with doorkit.is_now(w, "bo"):
            said = doorkit.talk(w, *ask)[1]["got"]
        assert said["v"] is None, f"an answer for another person's change: {said}"


@checks("DOOR-23")
def test_what_belongs_to_another_person_is_refused_with_that_persons_id():
    with doorkit.room() as w:
        doorkit.second(w)
        t = ended(w)
        w.cc("idea", "park", "--repo", world.REPO, "--text", "a thought")
        w.cc("goal", "new", "--repo", world.REPO, "--title", "An aim")
        idea, goal = (w.sql(f"SELECT id FROM {x}")[0]["id"] for x in ("ideas", "goals"))

        def rows():
            return {x: w.sql(f"SELECT * FROM {x} ORDER BY 1") for x in ("tasks", "jobs", "ideas", "goals", "names", "kv", "notes")}
        was = rows()
        with doorkit.is_now(w, "bo"):
            for words in (("rename", t, "Stolen"), ("task", "abandon", t, "--why", "not mine"), ("idea", "drop", idea, "--why", "not mine"),
                          ("goal", "note", goal, "--q", "Whose?", "--a", "Mine")):
                r = w.cc(*words, code=None)
                assert r.code and " ve" in r.err, f"{words}: {r}"
        now = rows()
        assert now == was, {x: (was[x], now[x]) for x in was if was[x] != now[x]}
        w.cc("rename", t, "Mine")


@checks("DOOR-23")
def test_the_door_itself_refuses_a_change_of_what_belongs_to_another_person():
    """A program that does not look for itself: the owner's own words to the door come from the other person's line."""
    with doorkit.room() as w:
        doorkit.second(w)
        t = ended(w)
        w.sql("CREATE TABLE kept AS SELECT * FROM tasks")
        with doorkit.relay(w) as seen:
            w.cc("rename", t, "Beta")
            words = [{"say": m} for m in doorkit.said_again(seen(), every=True)]
        w.sql("""SET session_replication_role = replica;
                 UPDATE tasks t SET (title, doc, version, updated) = (k.title, k.doc, k.version, k.updated) FROM kept k WHERE k.id = t.id""")      # as before
        was, greet = w.sql("SELECT * FROM tasks"), {"say": doorkit.greeting(w)}
        with doorkit.is_now(w, "bo"):
            said = doorkit.talk(w, greet, *words)
        assert w.sql("SELECT * FROM tasks") == was, said
        assert any(" ve" in text(a) for a in said[1:] if "error" in a.get("got", {})), said
        doorkit.talk(w, greet, *words)
        assert w.tasks()[t]["title"] == "Beta", "the same words of the owner were not taken: this scenario shows nothing"


@checks("DOOR-25")
def test_nobody_acts_under_a_name_of_the_core():
    with doorkit.room() as w:
        for name in ("ccbridge", "merge queue", "import", "github", "gate", "lab", "decider", "job"):
            for said in (name, "app:" + name):
                r = w.cc("--as", said, "log", "--kind", "decision", f"spoken as {name}", code=None)
                actors = [x["actor"] for x in w.sql(WHO.format(f"spoken as {name}"))]
                assert r.code or name not in actors, f"{name}: {actors}"


@checks("DOOR-27")
def test_a_person_the_administrator_paused_changes_nothing_while_their_job_goes_on():
    with doorkit.room() as w:
        t, _ = w.new("Alpha")
        w.working(t)
        w.sql("UPDATE people SET state = 'paused' WHERE id = 've'")
        r = w.cc(*w.words("Beta"), code=None)
        assert r.code and "paus" in r.err and len(w.tasks()) == 1, r
        w.let_go(t)
        w.ended(t)
        w.sql("UPDATE people SET state = 'active' WHERE id = 've'")
        w.cc("pause", "on")
        later, _ = w.queued("Gamma")
        w.cc("pause", "off")
        assert later in w.tasks()


@checks("DOOR-28", "DOOR-29")
def test_a_job_is_changed_by_its_own_runner_alone_and_only_in_what_is_the_runners():
    with doorkit.room(max_parallel=2) as w:
        (a, _), (b, _) = w.new("Alpha"), w.new("Beta")
        w.working(a, b)
        job, other = (w.jobs_of(t)[0]["id"] for t in (a, b))
        for runner in (job, other, "no-such-job"):
            said = doorkit.talk(w, {"say": doorkit.greeting(w, runner=runner)}, {"hear": 5})
            assert runner in text(said[0]) and "closed" in said[1], said

        def kept():
            return w.sql("SELECT id, cwd, person, task_id, host FROM jobs ORDER BY id")
        was = kept()
        bad = [storekit.record(w, job, cwd="/elsewhere"), storekit.record(w, job, person="bo"), storekit.record(w, job, signed=other, now_text="forged")]
        w.tick()
        assert set(bad) <= set(storekit.waiting(w)), f"taken: {set(bad) - set(storekit.waiting(w))}"
        assert kept() == was
        w.let_go(a, b)
        w.ended(a, b)                           # the real runners were served all the while


@differs("DOOR-42", "door", "a job spoke as somebody else")
def test_a_record_of_a_job_brings_state_events_and_no_others():
    with doorkit.room() as w:
        a, _ = w.new("Alpha")
        w.working(a)
        job, state = w.jobs_of(a)[0]["id"], {"kind": "state", "from_role": "ccbridge", "text": "forged"}
        bad = [storekit.record(w, job, events=[dict(state, **more)]) for more in ({"extra": 1}, {"kind": "answer"}, {"from_role": "ve"})]
        w.tick()
        stored = w.sql("SELECT kind, from_role, trust FROM events WHERE text = 'forged'")
        assert not stored, f"a job spoke as somebody else: {stored}"
        assert set(bad) <= set(storekit.waiting(w))


@differs("DOOR-41", "door", "was taken")
def test_a_job_stays_with_its_task():
    with doorkit.room() as w:
        a, _ = w.new("Alpha")
        w.working(a)
        job = w.jobs_of(a)[0]["id"]
        bad = [storekit.record(w, job, doc=doc) for doc in ({"id": job, "task": "another"}, {"id": job}, {"id": job, "task": a, "status": "done"})]
        w.tick()
        left = [x for x in bad if x in storekit.waiting(w)]
        assert left == bad, f"a record that takes the job from its task, or ends it, was taken: {len(bad) - len(left)} of {len(bad)}"
