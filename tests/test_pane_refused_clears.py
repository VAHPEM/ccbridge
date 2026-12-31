# -*- coding: utf-8 -*-
"""When the item of a refused call goes (`termrefused`): the very same call succeeds in that pane, or Ve dismisses it on Home. And what the hook costs
a pane on every call. The helpers are those of tests/test_pane_refused.py."""
import json
import os
import subprocess

import pytest
from term_helpers import ServerBase
from test_account_panes import w  # noqa: F401 - the world
from test_accounts import World, tmp_path, wait  # noqa: F401 - the short tmp_path
from test_pane_refused import AUTO, HOOK_JSON, RULE, WHY, auto, bash, bare, batch, fire, items, pane  # noqa: F401 - bare, pane: fixtures
from test_web_accounts import NODE, SERVER, accounts_doc, facts

from ccbridge import boardsock, repoid, termlaunch, termrefused, termsess

node = pytest.mark.skipif(not NODE, reason="node is not installed")


def ran(d, call):
    fire(d, "PostToolUse", {**call, "tool_response": {"stdout": "one"}})


@pytest.mark.parametrize("answer", [None, RULE, HOOK_JSON])
def test_the_same_call_that_succeeds_clears_it(pane, answer):  # noqa: F811
    d = pane.d()
    auto(d) if answer is None else batch(d, bash(), answer)
    assert len(items()) == 1
    ran(d, bash())
    assert items() == [] and not (d / "refused.json").exists()
    auto(d)                                                      # refused again: a new item that counts from one
    assert len(items()) == 1 and "times" not in items()[0]["why"]


def test_another_call_of_the_tool_does_not_clear_it(bare):  # noqa: F811
    auto(bare.d())
    ran(bare.d(), bash("git status"))
    ran(bare.d(), bash(tool="PowerShell"))
    fire(bare.d(), "PostToolBatch", {"tool_calls": [{**bash(), "tool_response": "Exit code 1"}]})
    assert len(items()) == 1


def test_a_file_tool_is_known_by_its_path(bare):  # noqa: F811
    def edit(path, new):
        return {**bash(tool="Edit"), "tool_input": {"file_path": path, "old_string": "a", "new_string": new}}
    auto(bare.d(), edit("/x/a", "b"))
    ran(bare.d(), edit("/x/b", "b"))
    assert [x["refused"] for x in items()] == ["/x/a"]
    ran(bare.d(), edit("/x/a", "c"))
    assert items() == []


def test_only_that_pane_clears_it(pane):  # noqa: F811
    pane.open(pane.b)
    for repo in (pane.a, pane.b):
        auto(pane.d(repo))
    ran(pane.d(pane.b), bash())
    (x,) = items()
    assert x["dismiss"]["repo"] == repoid.pane_id(pane.a)


def test_dismissed(bare):  # noqa: F811
    auto(bare.d())
    auto(bare.d(), bash("other"))
    one = next(x for x in items() if x["refused"] == "other")["dismiss"]
    assert termrefused.dismiss(one["repo"], 1, one["id"]) is True
    assert termrefused.dismiss(one["repo"], 1, one["id"]) is False and termrefused.dismiss(one["repo"], 2, one["id"]) is False
    assert [x["refused"] for x in items()] == [bash()["tool_input"]["command"]]
    auto(bare.d(), bash("other"))
    assert len(items()) == 2


def test_dismissed_before_its_batch_ends_stays_dismissed(bare):  # noqa: F811
    """The batch of a message with a long call names the refusal once more, minutes later."""
    call = bash()
    fire(bare.d(), "PermissionDenied", {**call, "reason": WHY})
    x = items()[0]["dismiss"]
    termrefused.dismiss(x["repo"], 1, x["id"])
    assert items() == [] and (bare.d() / "refused.json").exists()
    batch(bare.d(), call, AUTO)
    assert items() == [] and not (bare.d() / "refused.json").exists()


def test_it_outlives_a_restart_of_the_pane(pane):  # noqa: F811
    auto(pane.d())
    pane.stop(pane.a)
    pane.pane(pane.a)
    assert len(items()) == 1


def test_the_hook_is_cheap(bare, tmp_path):  # noqa: F811
    """Python starts for a batch only when it holds a refusal's words, for a success only while something is recorded; it loads nothing of ccbridge."""
    log, fake = tmp_path / "started", tmp_path / "py"
    fake.write_text(f"#!/bin/sh\necho x >> {log}\n")
    fake.chmod(0o755)
    hooks = termrefused.hooks({}, str(fake), termlaunch.DIR_SLOT)

    def starts(event, payload):
        log.write_text("")
        subprocess.run(["sh", "-c", hooks[event][0]["hooks"][0]["command"].replace(termlaunch.DIR_SLOT, str(bare.d()))], input=json.dumps(payload),
                       text=True, check=True, timeout=20)
        return len(log.read_text().split())
    big = {"tool_calls": [{**bash(), "tool_response": "fine \\ $x `y` " * 100000}]}
    assert (starts("PostToolBatch", big), starts("PostToolUse", bash())) == (0, 0)
    assert starts("PostToolBatch", {"tool_calls": [{**bash(), "tool_response": RULE}]}) == 1
    auto(bare.d())
    assert starts("PostToolUse", bash()) == 1
    code = "import runpy, sys; sys.argv = ['x']\ntry: runpy.run_path(%r, run_name='__main__')\nexcept SystemExit: pass\nprint([m for m in sys.modules if 'ccbridge' in m])"
    r = subprocess.run(["python3", "-I", "-c", code % termrefused.__file__], capture_output=True, text=True, timeout=20)
    assert r.stdout.strip() == "[]", r.stderr


class RefusedServer(ServerBase):
    URL = "/api/term/refused"

    def post(self, body, login=True):
        st, _, out = self.req(self.URL, "POST", headers={boardsock.LOGIN: self.login} if login else {}, body=body)
        return st, json.loads(out)

    def test_dismiss_over_http(self):
        d = termsess.pane_dir(self.key, 1)
        termrefused.note(str(d), "batch", {"tool_calls": [{**bash(), "tool_response": RULE}]})
        (x,) = termrefused.load(str(d))
        body = {"repo": self.key, "pane": 1, "id": x["id"]}
        self.assertEqual(self.post(body, login=False)[0], 401)
        self.assertEqual(self.post({**body, "repo": "nope"})[0], 404)
        for bad in ({"pane": 0}, {"pane": "../1"}, {"pane": None}, {"id": "../../x"}, {"id": 5}):
            self.assertEqual(self.post({**body, **bad})[0], 400, bad)
        self.assertEqual(len(termrefused.load(str(d))), 1)
        self.assertEqual(self.post(body), (200, {"dismissed": True}))
        self.assertEqual((self.post(body), os.path.exists(d / "refused.json")), ((200, {"dismissed": False}), False))


def home(body, status):
    from test_web_home import PRELUDE
    js = PRELUDE + SERVER % (json.dumps(accounts_doc()), json.dumps(facts())) + """(async () => {
      const X = {id: "k/1:refused:1", kind: "pane", title: "repo · pane 1: auto mode refused a Bash call", why: "repo: refused (why). Open the pane", since: null,
        link: "#/terminal/0123456789ab/1", action: "Open the pane", command: null, plan: null, ask: null, refused: "<b>rm</b> x", dismiss: {repo: "k", pane: 1, id: "0123456789abcdef"}};
      const sent = [], api = require(W + "/board_repo_dialog.js").makeApi(async (p, o) => { sent.push([p, o.method, JSON.parse(o.body)]);
        if (STATUS === 200) t0.home = Object.assign(home(), {needs_you: []});
        return {status: STATUS, text: async () => JSON.stringify(STATUS === 200 ? {dismissed: true} : {error: "disk full"})}; });
      t0.home = Object.assign(home(), {needs_you: [X]});
      const t = await boot({boot: {accounts: require(W + "/accounts.js"), accountsApi: api}}), box = () => part(t, "needs");
    """.replace("STATUS", str(status)) + body + \
        "})().then((o) => { process.stdout.write(JSON.stringify(o)); process.exit(0); }, (e) => { console.error(e.stack); process.exit(1); });"
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout)


PRESS = """const words = () => box().byClass("hbtn").map((b) => b.textContent), before = words(), code = box().findAll((e) => e.tagName === "CODE").map((e) => e.textContent);
  box().byClass("hbtn").find((b) => b.textContent === "Dismiss").click(); await t.settle();
  return {before, code, sent, after: words(), text: box().textContent};"""


@node
def test_dismiss_on_home():
    out = home(PRESS, 200)
    assert out["before"] == ["Dismiss", "Open the pane"] and out["code"] == ["<b>rm</b> x"]             # as text; nothing offers to copy and run it
    assert out["sent"] == [["/api/term/refused", "POST", {"repo": "k", "pane": 1, "id": "0123456789abcdef"}]] and out["after"] == []


@node
def test_dismiss_on_home_that_fails_says_so():
    out = home(PRESS, 500)
    assert out["after"] == ["Dismiss", "Open the pane"] and "Not dismissed: disk full." in out["text"]
