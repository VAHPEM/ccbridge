# -*- coding: utf-8 -*-
"""A pane the usage limit cut goes on when usage is back (`termlimit`), also while its question waits in the queue: a
queued question parks only what needs its answer, so it holds no pane. Panes are folders; no real pane is started."""
from test_pane_goes_on import live, work  # noqa: F401 - fixtures
from test_pane_restore import env  # noqa: F401 - fixture
from test_usage_back import world  # noqa: F401 - fixture

from ccbridge import askq, askq_file, config


def test_askq_queued_question_holds_no_pane_when_usage_is_back(world):  # noqa: F811
    d, home = world.make(2, cut=False), config.home()
    with askq_file.locked(home):
        entry = askq_file.store(home, [askq_file.clean({"question": "Which port?"})], repo="", pane=2, plan="", task="",
                                asked_by="repoA/p2", parks="")[0][0]
    world.fail(d)
    world.says("ok")
    assert world.round() == {2: "waits for usage"}
    assert world.round(15) == {2: "restarted"} and len(world.env.calls) == 1
    assert askq_file.read(askq_file.path_of(home, entry["id"]))["state"] == askq.OPEN
