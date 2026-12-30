# -*- coding: utf-8 -*-
"""Two people on one board, in one account (docs/design/APP-ONLY.md, "People"; `two_people`): every address asked as both, no terminal of
the other opens, what the real pages show each of them in headless Chrome, private repositories (403) with the store on (STORE.md 3.2,
the suite's own PostgreSQL); and with one person, that nothing of it is there."""
import contextlib
import json
import os
import pwd
import socket
import threading
import time
import unittest
from unittest import mock

import store_both
from chrome_page import CHROME
from chrome_shell import page as shell_page
from term_helpers import ServerBase, WSClient, no_machine, sh, wait_until
from two_people import TwoPeople

from ccbridge import (boardforward, boardpeople, boardsock, config, jobs, orch_ident, pause, stopall, store, store_paused, store_people, tasks, termauth, termsess,
                      termwait, webmachine, webpeople, webterm, webterm_control)

HAS = "(s) => { const e = document.querySelector(s); return !!e && e.getClientRects().length > 0; }"
PLANS = "[...document.querySelectorAll('a.pl-prow')].map((e) => e.getAttribute('href').split('/').pop()).sort()"


@contextlib.contextmanager
def page(login, path, connect=None):
    """-> (js, until): `until(expression)` waits up to 20 s for it to be true in the page."""
    with shell_page(login, path, connect=connect) as (_shell, _call, js):
        def until(expression):
            if not wait_until(lambda: js(f"!!({expression})"), 20, 0.1):
                raise AssertionError(expression + "\n" + str(js("document.body.innerText"))[-1500:])
        yield js, until


class Answers(TwoPeople):
    def test_people_a_question_of_the_other_does_not_need_you(self):
        self.plan("p-ve", "ve:repo/p1", "of ve")
        self.plan("p-ana", "ana:repo/p1", "of ana")
        for who, other in (("ve", "ana"), ("ana", "ve")):
            home = {p["id"]: p for p in self.ask(who, "/api/home.json")[1]["plans"]}
            self.assertEqual({k: p["state"] for k, p in home.items()}, {f"p-{who}": "needs_you", f"p-{other}": "waiting"})
            self.assertEqual(home[f"p-{other}"]["now"], f"waits for {other}'s answer: of {other}")

    def test_people_a_run_with_another_folder_name_is_its_owners(self):
        for tid, run in (("t-same", "t-same"), ("t-other", "r-other")):
            self.task(tid, self.repo)
            p = self.home / "tasks" / tid / "task.json"
            p.write_text(json.dumps(dict(json.loads(p.read_text()), status="running", beacon_run=str(self.runs / run), owner="ana:repo/p1",
                                         needs_ve={"question": "Q of " + tid, "since": "2026-12-26T10:00:00+0700"})))
            (self.runs / run).mkdir(exist_ok=True)
        for who, asked in (("ana", {"t-same", "r-other"}), ("ve", set())):
            doc = self.ask(who, "/api/runs.json")[1]
            self.assertEqual({r["id"]: r["person"] for r in doc["runs"]}, {"t-a": "ve", "t-same": "ana", "r-other": "ana"})
            self.assertEqual({n["run"] for n in doc["needs"] if n["who"] == "ve"}, asked)
            self.assertEqual({n["id"].rsplit(":", 1)[0] for n in self.ask(who, "/api/home.json")[1]["needs_you"]}, asked)

    def test_people_the_model_servers_button_is_the_administrators(self):
        no_machine(self)
        doc = webmachine.build("2h", dict(config.load(), prometheus_url="", support_model_url="http://127.0.0.1:9"))
        doc["now"]["services"][0]["sleep"] = "awake"                      # a real document, as if the model answered
        doc = json.loads(json.dumps(doc))
        with mock.patch.object(webmachine, "body", return_value=(200, json.dumps(doc).encode())):
            self.assertEqual(self.ask("ve", "/api/machine.json"), (200, doc))
            hers = self.ask("ana", "/api/machine.json")
            for row in doc["now"]["services"]:
                row.pop("sleep", None)
            self.assertEqual(hers, (200, doc))


@unittest.skipUnless(CHROME, "Google Chrome is not installed")
class Pages(TwoPeople):
    def setUp(self):
        no_machine(self)
        super().setUp()
        self.plan("p-ve", "ve:repo/p1", "of ve")
        self.plan("p-ana", "ana:repo/p1", "of ana")
        for who in ("ve", "ana"):
            d = self.home / "tasks" / f"p-{who}"
            with open(d / "decisions.md", "a", encoding="utf-8") as f:
                f.write(f"\n## 2026-12-26T10:10:00+0700 · answer Q1 P1\npane=-\nQ (need_info): Dark or light?\nA: Dark for {who}.\nWhy: x\n")

    def test_people_pages_each_sees_their_own(self):
        waits = {self.key: [{"pane": 1, "at": 1, "kind": "question", "name": "repo"}]}
        with mock.patch.object(termwait, "all_waiting", lambda *a, **k: waits):
            for who, other in (("ve", "ana"), ("ana", "ve")):
                with self.subTest(who=who), page(self.login if who == "ve" else self.her_login, "/#/plans",
                                                 self.her_connect if who == "ana" else None) as (js, until):
                    until(f"{PLANS}.length === 2")
                    self.assertEqual(js(f"({HAS})('#ctl button')"), True)                      # each for their own work
                    self.assertEqual(js("document.querySelectorAll('.pl-chip.need').length > 0"), True)
                    self.assertEqual(js("[...document.querySelectorAll('a.pl-prow')].filter((e) => e.querySelector('.pl-chip.need')).map((e) => "
                                        "e.getAttribute('href').split('/').pop())"), [f"p-{who}"])
                    js("document.querySelector('[data-k=\"whose:mine\"]').click()")
                    until(f"{PLANS}.join() === 'p-{who}'")
                    js("document.querySelector('[data-k=\"whose:all\"]').click()")
                    until(f"{PLANS}.length === 2")
                    for of in (who, other):
                        js(f"location.hash = '#/r/repo/plan/p-{of}'")
                        until(f"document.body.textContent.includes('Dark for {of}.')")
                        self.assertEqual(js("[...document.querySelectorAll('.pl-dec button')].some((b) => b.textContent === 'Change')"), of == who)
                    self.assertEqual(js("window.ccbErrors"), [])

    def test_people_without_a_terminal_server_of_ones_own_the_header_has_no_buttons(self):
        with mock.patch.object(boardpeople, "terminals", lambda: {"ve": boardsock.path("term")}), \
                mock.patch.object(orch_ident, "several", return_value=True), page(self.her_login, "/#/plans", self.her_connect) as (js, until):
            until(f"{PLANS}.length === 2")
            self.assertEqual(js(f"({HAS})('#ctl button')"), False)


@unittest.skipUnless(CHROME, "Google Chrome is not installed")
class Alone(ServerBase):
    def setUp(self):
        no_machine(self)
        super().setUp()

    def test_people_with_one_person_nothing_of_it_is_there(self):
        self.srv.RequestHandlerClass.web_dir = None
        self.task("p-x", self.repo)
        with page(self.login, "/#/plans") as (js, until):
            until("document.body && document.body.textContent.includes('p-x')")
            self.assertEqual(js("document.querySelectorAll('[data-k^=\"whose:\"]').length"), 0)
            until(f"({HAS})('#ctl button')")

    def test_people_the_terminal_tab_says_that_its_server_is_away_and_when_it_is_back(self):
        self.srv.RequestHandlerClass.web_dir = None
        real, down = boardforward._connect, []

        def connect(at):
            if down:
                raise boardsock.Stopped("away")
            return real(at)
        with mock.patch.object(boardforward, "_connect", connect), page(self.login, "/#/terminal") as (js, until):
            until("document.querySelector('.trepo')")
            js("location.hash = '#/plans'")
            until("document.body.textContent.includes('No plan is open.')")
            down.append(1)
            js("location.hash = '#/terminal'")
            until("document.body.textContent.includes('The terminal server does not answer')")
            js("location.hash = '#/plans'")
            until("document.body.textContent.includes('No plan is open.')")
            js("location.hash = '#/terminal'")
            down.clear()
            until("document.querySelector('.trepo') && !document.body.textContent.includes('The terminal server does not answer')")


class Two(TwoPeople):
    def setUp(self):
        no_machine(self)
        super().setUp()

    def test_two_every_address_as_both(self):
        self.plan("p-ve", "ve:repo/p1", "of ve")
        self.plan("p-ana", "ana:repo/p1", "of ana")
        waits = {"ve": {self.key: [{"pane": 1, "at": 1, "kind": "question", "name": "repo"}]}}
        with mock.patch.object(termwait, "all_waiting", lambda *a, **k: waits["ve"]):
            for who in ("ve", "ana", "ve"):                              # the third time: from what is kept
                with self.subTest(who=who):
                    st, doc = self.ask(who, "/api/runs.json")
                    self.assertEqual((st, doc["me"]), (200, {"id": who, "admin": who == "ve", **({"controls": True} if who == "ana" else {})}))
                    self.assertEqual({r["id"]: r["person"] for r in doc["runs"]}, {"t-a": "ve", "p-ve": "ve", "p-ana": "ana"})
                    asked = {n["run"] for n in doc["needs"] if n["who"] == "ve"}
                    self.assertEqual(asked, {f"p-{who}"})
                    self.assertEqual(doc["terminal_waiting"], int(who == "ve"))
                    since = self.ask(who, "/api/runs-delta.json?since=0")[1]
                    self.assertEqual(since["doc"]["me"], doc["me"])
                    home = self.ask(who, "/api/home.json")[1]["needs_you"]
                    self.assertEqual({n["title"] for n in home if n["kind"] == "decision"}, {f"of {who}"})
                    self.assertEqual(sum(n["kind"] == "pane" for n in home), int(who == "ve"))
                    self.assertEqual(self.ask(who, "/api/plans.json")[0], 200)
                    for path in ("/", "/api/eureka.json", "/api/map.json", "/api/plan/p-ve.json", "/api/plan/p-ana.json",
                                 "/api/task/t-a.json", "/api/run/p-ana.json", "/api/run/p-ve.json", "/api/machine.json", "/api/machine-live.json"):
                        self.assertEqual(self.ask(who, path)[0], 200, path)
                    self.assertEqual(self.ask(who, "/api/nothing.json")[0], 404)
                    own = [str(self.repo) if who == "ve" else str(self.her_repo)]
                    self.assertEqual([r["path"] for r in self.ask(who, "/api/term/repos")[1]["repos"]], own)
        seen = {who: (self.ask(who, "/api/term/panes?markers=1"), self.ask(who, "/api/term/eurekas")) for who in ("ve", "ana")}
        for who, answers in seen.items():
            self.assertEqual([a[0] for a in answers], [200, 200])
            self.assertNotIn(self.her_key if who == "ve" else self.key, json.dumps(answers))

    def test_two_every_terminal_address_with_the_others_key_and_login(self):
        """Ana's request goes to her server alone: Ve's repository is unknown there, his login no login. And the other way round."""
        rows = {"ve": (self.her_key, self.her_login), "ana": (self.key, self.login)}
        for who, (key, login) in rows.items():
            for path, methods in webterm.ENDPOINTS.items():
                if path in webterm.FACTORY or path == "/api/term/repos":
                    continue
                for method in methods.split(", "):
                    body = json.dumps({"repo": key, "pane": 1, "op": "open", "path": "x"}).encode() if method == "POST" else b""
                    with self.subTest(who=who, path=path, method=method):
                        q = "" if body else f"?repo={key}&pane=1"
                        self.assertEqual(self.ask(who, path + q, method, body, login)[0], 401)
                        # accounts: GET lists the asker's own and POST names repositories in `repos`: the test below
                        if path not in ("/api/term/repos/new", "/api/term/repos/forget", "/api/term/accounts"):
                            self.assertEqual(self.ask(who, path + q, method, body)[0], 404)

    def test_two_the_claude_accounts_of_the_other_are_neither_shown_nor_changed(self):
        """Every request about accounts that names the other's repository, with no login, an ordinary one and the window's."""
        path, homes = "/api/term/accounts", {"ve": self.home, "ana": self.hers}
        mine = {"ve": ("willow", self.key, self.repo), "ana": ("heron", self.her_key, self.her_repo)}
        private, window = {}, {}
        for n, (who, (name, key, repo)) in enumerate(mine.items(), 1):
            main, second = homes[who] / "claude", homes[who] / "accounts" / name        # both folders are this person's own
            for at, mail in ((main, f"{who}-main@example.invalid"), (second, f"{name}@example.invalid")):
                at.mkdir(parents=True, mode=0o700)
                (at / ".credentials.json").write_text("{}")
                (at / ".claude.json").write_text(json.dumps({
                    "hasCompletedOnboarding": True, "oauthAccount": {"emailAddress": mail},
                    "projects": {os.path.realpath(repo): {"hasTrustDialogAccepted": True}}}))
            (homes[who] / "accounts.json").write_text(json.dumps({
                "version": 1, "main": {"set": str(main)}, "default": "main", "repos": {key: name}, "talks": {},
                "accounts": {name: {"id": str(n) * 16}}}))
            private[who] = [key, name, f"{who}-main@", str(repo), os.path.realpath(repo), f'"{os.path.basename(repo)}"', str(n) * 16]
            with mock.patch.dict(os.environ, CCBRIDGE_HOME=str(homes[who])):
                window[who] = termauth.new_login(accounts=True)
        states = lambda: [(h / "accounts.json").read_bytes() for h in homes.values()]     # noqa: E731
        before = states()
        for who, other in (("ve", "ana"), ("ana", "ve")):
            (name, key, _), (others, theirs, _) = mine[who], mine[other]
            use = lambda account, repo, **more: json.dumps({"account": account, "repos": [repo], **more}).encode()   # noqa: E731
            own_id, their_id = private[who][-1], private[other][-1]
            asked = [("GET", f"{path}?repo={theirs}", b"", 200),                   # 200, not 404: the list of the asker's own accounts
                     ("POST", path, use(name, theirs), 200),                      # 200: each repository is answered for itself, here refused
                     ("POST", path, use("main", theirs), 200),
                     ("POST", path, use(name, theirs, confirm=name, id=own_id, jobs=[]), 200),
                     ("POST", path, use("main", theirs, confirm="main", id="main", jobs=[]), 200),
                     ("POST", path, use(others, theirs), 400),                    # the other's account is none
                     ("POST", path, use(others, theirs, confirm=others, id=their_id, jobs=[]), 400)]
            for kind, login in (("none", None), ("ordinary", True), ("window", window[who])):
                for method, at, body, status in asked:
                    want = 401 if login is None else 403 if login is True and method == "POST" else status
                    with self.subTest(who=who, login=kind, method=method, body=body):
                        st, doc = self.ask(who, at, method, body, login)
                        self.assertEqual(st, want, doc)
                        text = json.dumps(doc, ensure_ascii=False)
                        self.assertEqual([x for x in private[other] if x in text], [])
                        self.assertEqual(states(), before)
                        if want == 200 and method == "GET":                       # and it is the real list, with this person's own
                            self.assertEqual([x for x in private[who][:-1] if x not in text], [])
                        elif want == 200:
                            self.assertEqual([(r.get("done", False), bool(r["refused"])) for r in doc["repos"]], [(False, True)])
            st, doc = self.ask(who, path, "POST", use(name, key), window[who])    # the same call about the asker's own is answered in full
            self.assertEqual((st, doc["repos"][0]["key"], doc["repos"][0]["from"]), (200, key, name))

    def test_two_no_terminal_of_the_other_opens(self):
        script = sh("echo of-$PWD; exec /bin/cat")
        for home, key, repo in ((self.home, self.key, self.repo), (self.hers, self.her_key, self.her_repo)):
            with mock.patch.dict(os.environ, CCBRIDGE_HOME=str(home)), mock.patch.object(termsess, "pane_command", script):
                termsess.start(key, str(repo), 1)
        for who, key, repo, other in (("ve", self.key, self.repo, self.her_key), ("ana", self.her_key, self.her_repo, self.key)):
            head = {boardsock.LOGIN: self.login if who == "ve" else self.her_login}
            con = self.her_connect if who == "ana" else None
            c = WSClient(f"/api/term/ws?repo={key}&pane=1", head, con)
            self.addCleanup(c.close_sock)
            self.assertEqual(c.status, 101)
            c.read_until(lambda o, r=repo: b"of-" + os.fsencode(r) in o)
            no = WSClient(f"/api/term/ws?repo={other}&pane=1", head, con)
            self.addCleanup(no.close_sock)
            self.assertEqual(no.status, 404)
        self.assertEqual(self.ask("ana", "/api/term/close", "POST", json.dumps({"repo": self.key, "pane": 1}).encode())[0], 404)
        self.assertEqual(termsess.status(self.key, 1)["state"], "running")

    def hers_alone(self, act):
        """`act()` is Ana's Stop all or Pause: her job ends, Ve's runs on, and nothing in Ve's home says that anything stopped."""
        (his, his_p), (her, her_p) = self.job_of("ve"), self.job_of("ana")
        act()
        self.assertIsNotNone(her_p.wait(20))
        self.assertEqual(her.parent, self.hers / "jobs")
        self.assertIsNone(his_p.poll())
        self.assertEqual(json.loads((his / "meta.json").read_text())["status"], "running")
        self.assertFalse([n for n in ("pause.json", "stopall.json") if (self.home / n).exists()])

    def control(self, who, **doc):
        return self.ask(who, webterm.CONTROL, *(("POST", json.dumps(doc).encode()) if doc else ()))

    @contextlib.contextmanager
    def ves_brake(self):
        """Nothing that Ana asks may reach the brake of the board's own process, which is Ve's."""
        with mock.patch.object(stopall, "stop_all") as stop, mock.patch.object(stopall, "restart_all") as again, mock.patch.object(pause, "pause") as hold, \
                mock.patch.object(pause, "resume") as go, mock.patch.object(stopall, "status", return_value={"state": "running"}), \
                mock.patch.object(store_paused, "put") as put:
            yield
            self.assertFalse([m for m in (stop, again, hold, go, put) if m.called])

    def refused(self):
        """What acts on more than Ana's own work: the machine, and "pause this person"."""
        no = (403, {"error": boardforward.ADMIN})
        for method, body in (("GET", b""), ("POST", b'{"op": "sleep"}'), ("POST", b'{"op": "wake"}')):
            for login in (True, self.login):                             # also with Ve's login
                self.assertEqual(self.ask("ana", "/api/term/machine", method, body, login), no)
        for action in webterm_control.PERSON_ACTIONS:
            for of in ("ve", "ana", "bo"):
                self.assertEqual(self.control("ana", action=action, person=of), no)

    def test_two_the_factory_is_the_administrators_but_for_ones_own_brake(self):
        self.assertEqual(set(webterm.FACTORY), {"/api/term/machine", webterm.CONTROL})      # a new address: say here what she may do there
        with self.ves_brake():
            self.refused()
            for body in (b'{"action": "stop"}', b'{"action": "pause"}'):                    # Ve's login is none in her home
                self.assertEqual(self.ask("ana", webterm.CONTROL, "POST", body, self.login)[0], 401)
            self.assertFalse((self.hers / "pause.json").exists() or (self.hers / "stopall.json").exists())
            self.assertEqual(self.ask("ve", webterm.CONTROL)[0], 200)

    def test_two_pause_of_the_second_person_is_for_her_own_work(self):
        def act():
            st, doc = self.control("ana", action="pause")
            self.assertEqual((st, doc["counts"]["jobs"], doc["pause"]["paused"]), (200, 1, True))
        with self.ves_brake():
            self.hers_alone(act)
            st, doc = self.control("ana")
            self.assertEqual((st, doc["pause"]["paused"], "people" in doc), (200, True, False))
        self.assertFalse(self.control("ve")[1]["pause"]["paused"])
        with self.ves_brake():
            st, doc = self.control("ana", action="continue")
            self.assertEqual((st, doc["pause"]["paused"]), (200, False))

    def test_two_stop_all_of_the_second_person_is_for_her_own_work(self):
        def act():
            st, doc = self.control("ana", action="stop", mode="now")
            self.assertEqual((st, [x["job"] for x in doc["stopped"]["jobs"]]), (200, ["job-ana"]))
        with self.ves_brake():
            self.hers_alone(act)
            self.assertTrue((self.hers / "stopall.json").exists())
            self.assertEqual(self.ask("ana", webterm.CONTROL + "?preview=restart")[0], 200)

    def test_two_the_second_person_while_the_store_is_away(self):
        """Only the store knows that there are two people, and it does not answer: neither here nor to her own terminal server."""
        rows = {"ana": self.hers / "run" / "term.sock"}
        with mock.patch.object(boardpeople, "terminals", lambda: rows), mock.patch.object(orch_ident, "several", side_effect=store.Down("away")) as several:
            with self.ves_brake():
                self.refused()
                self.hers_alone(lambda: self.assertEqual(self.control("ana", action="pause")[0], 200))
                self.assertEqual(self.ask("ve", webterm.CONTROL)[0], 200)
            self.assertEqual((boardpeople.me("ana"), boardpeople.me("ve")), ({"id": "ana", "admin": False, "controls": True}, None))
            several.side_effect, several.return_value = None, False      # the store is back, and she is alone
            self.assertEqual((boardpeople.admin("ana"), boardpeople.me("ana")), (True, None))

    def test_two_without_a_terminal_server_of_ones_own_a_sentence_says_so(self):
        """None known, one that is away, one of an earlier version: nothing is stopped, and never a bare 404 or 405."""
        own = boardsock.path("term")
        posts = ({}, {"action": "stop"}, {"action": "pause"})
        with self.ves_brake(), mock.patch.object(orch_ident, "several", return_value=True):
            for rows, error in (({"ve": own}, boardforward.NONE), ({"ve": own, "ana": own}, boardforward.ADMIN)):
                with self.subTest(error=error), mock.patch.object(boardpeople, "terminals", lambda rows=rows: rows):
                    for doc in posts:
                        self.assertEqual(self.control("ana", **doc), (403, {"error": error}))
                    self.assertEqual(boardpeople.me("ana"), {"id": "ana", "admin": False})          # her page has no buttons for it
            with mock.patch.object(boardpeople, "terminals", lambda: {"ve": own, "ana": self.tmp / "none.sock"}):
                for doc in posts:
                    self.assertEqual(self.control("ana", **doc), (503, {"error": boardforward.DOWN, "terminal": "down"}))
            for status in (b"404 Not Found", b"405 Method Not Allowed"):
                at = self.tmp / f"o{status[:3].decode()}.sock"
                self.old_server(at, b"HTTP/1.0 " + status + b"\r\nContent-Length: 4\r\n\r\nold\n")
                with mock.patch.object(boardpeople, "terminals", lambda at=at: {"ve": own, "ana": at}):
                    for doc in posts:
                        self.assertEqual(self.control("ana", **doc), (503, {"error": boardforward.OLD, "terminal": "old"}))
                    self.assertEqual(self.ask("ana", "/api/term/panes?repo=x")[0], int(status[:3]))   # any other address: byte for byte

    def old_server(self, at, answer):
        """A terminal server that says `answer` to everything, in pieces, as a socket may give it."""
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(at))
        s.listen(8)
        self.addCleanup(s.close)
        boardsock.write_record("c" * 16, at)

        def serve():
            with contextlib.suppress(OSError):
                while True:
                    c = s.accept()[0]
                    with c:
                        c.recv(65536)
                        for part in (answer[:5], answer[5:]):
                            c.sendall(part)
                            time.sleep(0.05)
        threading.Thread(target=serve, daemon=True).start()


class Private(TwoPeople):
    def setUp(self):
        super().setUp()
        db = store_both.turn_on(self.home)
        self.addCleanup(db.drop)
        self.addCleanup(store.close)
        cfg = json.loads((self.home / "config.json").read_text())
        (self.home / "config.json").write_text(json.dumps(dict(cfg, beacon_runs=str(self.runs))))
        with store.Writer("ve").transaction() as tx:
            tx.run("UPDATE people SET account = %(a)s, slots = 2", {"a": pwd.getpwuid(os.getuid()).pw_name})
            tx.run("INSERT INTO people (id, name, account, slots) VALUES ('ana', 'Ana', 'x-ana', 2)")
        for who in ("ve", "ana", "all"):
            d = self.tmp / f"r-{who}"
            d.mkdir()
            owner = "ana" if who == "ana" else "ve"
            t = tasks.new_task(f"secret of {who}", task_id=f"t-{who}", repo=str(d), beacon_run=str(self.runs / f"run-{who}"))
            t.update(owner=f"{owner}:r/p1", mode="plan", status="active")
            (self.runs / f"run-{who}").mkdir()
            (self.runs / f"run-{who}" / "graph.json").write_text(json.dumps({"title": f"secret of {who}", "nodes": [], "run": {"id": f"run-{who}"}}))
            with store.Writer("ve").transaction() as tx:
                tx.run("UPDATE tasks SET person = %(p)s WHERE id = %(id)s", {"p": owner, "id": f"t-{who}"})
                tx.run("UPDATE repos SET person = %(p)s WHERE key = (SELECT repo FROM tasks WHERE id = %(id)s)", {"p": None if who == "all" else who, "id": f"t-{who}"})
            jobs.new_job("work", "claude", cwd=str(d)).end("done", {"usage": {"input": 7, "sessions": 1}})
        self.assertTrue(config.load()["store"])

    def test_private_pages_answer_403_and_no_list_names_them(self):
        for who, other in (("ve", "ana"), ("ana", "ve"), ("ve", "ana")):                    # the third time: from what is kept
            for path in ("/api/runs.json", "/api/runs-delta.json", "/api/home.json", "/api/plans.json", "/api/eureka.json", "/api/map.json"):
                with self.subTest(who=who, path=path):
                    st, doc = self.ask(who, path)
                    self.assertEqual(st, 200)
                    self.assertNotIn(f"secret of {other}", json.dumps(doc))
                    self.assertNotIn(f"r-{other}", json.dumps(doc))
            with self.subTest(who=who, what="the tokens of jobs without a task"):
                used = self.ask(who, "/api/runs.json")[1]["usage"]["people"]
                self.assertEqual(sorted(r["name"] for p in used for r in p["repos"]), ["r-all", f"r-{who}"])
            for kind in ("plan", "task", "run"):
                with self.subTest(who=who, kind=kind):
                    for name in (f"run-{other}", f"t-{other}"):                                # by its run's name and by its task's
                        st, doc = self.ask(who, f"/api/{kind}/{name}.json")
                        self.assertEqual((st, "secret" in json.dumps(doc)), (403, False), name)
                    for mine in (f"run-{who}", "run-all"):
                        self.assertEqual(self.ask(who, f"/api/{kind}/{mine}.json")[0], 404 if kind == "task" else 200, mine)      # they are plans
                    self.assertEqual(self.ask(who, f"/api/{kind}/nothing.json")[0], 404)

    def test_private_pages_while_the_store_is_away(self):
        """What the store let a person see a moment ago stays open to them, and to nobody else; all other pages stay closed."""
        def ask(who, name):
            return self.ask(who, f"/api/run/run-{name}.json")
        down = mock.patch.object(store_people, "place", side_effect=store.StoreError("the store is down"))
        self.assertEqual([ask("ve", "ve")[0], ask("ana", "ve")[0], ask("ana", "all")[0]], [200, 403, 200])
        with down:
            for _ in range(3):                                                    # an open page asks on: it stays open
                for k in webpeople._open:
                    webpeople._open[k] -= webpeople.OPEN_KEEP / 2
                self.assertEqual((ask("ve", "ve")[0], ask("ana", "all")[0]), (200, 200))
            for who, name in (("ana", "ve"), ("ve", "ana"), ("ve", "all")):       # refused before, or never asked for
                st, doc = ask(who, name)
                self.assertEqual((st, "secret" in json.dumps(doc), doc["store"]), (503, False, "down"), (who, name))
                self.assertIn("stays closed: StoreError: the store is down", doc["error"])
            for k in webpeople._open:
                webpeople._open[k] -= webpeople.OPEN_KEEP + 1
            self.assertEqual(ask("ve", "ve")[0], 503)                             # left alone too long
        self.assertEqual((ask("ve", "ve")[0], ask("ve", "all")[0]), (200, 200))
        with store.Writer("ve").transaction() as tx:
            tx.run("UPDATE tasks SET person = 'ana' WHERE id = 't-all'")              # else the store refuses: open work of somebody else
            tx.run("UPDATE repos SET person = 'ana' WHERE key = (SELECT repo FROM tasks WHERE id = 't-all')")
        self.assertEqual(ask("ve", "all")[0], 403)
        with down:
            self.assertEqual((ask("ve", "ve")[0], ask("ve", "all")[0]), (200, 503))   # the last answer about it was no


if __name__ == "__main__":
    unittest.main()
