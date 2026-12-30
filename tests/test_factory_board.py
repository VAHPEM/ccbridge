# -*- coding: utf-8 -*-
"""The board of a core that has an account of its own (`boardvouch`): it has nobody's logins and sees nobody's processes, so the caller's own terminal
server says who asks; the administrator's Stop all goes to their terminal server; "pause this person" and the slots alone are done in the core."""
import json
from unittest import mock

from two_people import TwoPeople

from ccbridge import boardpeople, boardvouch, corehome, orch_base, store_paused, term_server, termauth, webapproval, webask, webterm, webterm_control


class Core(TwoPeople):
    def setUp(self):
        super().setUp()
        self.put = mock.Mock(return_value="done")
        for target, name, new in ((corehome, "is_core", lambda: True), (term_server.corehome, "is_person", lambda: True),
                                  (store_paused, "put", self.put), (boardpeople, "own", lambda: "ve"),   # her server and the board are one process here
                                  (webterm_control, "_others", lambda p: [])):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)

    def say(self, who, path, login=True, **doc):
        return self.ask(who, path, "POST", json.dumps(doc).encode(), login=login)

    def test_factory_board_an_answer_is_judged_where_the_person_is(self):
        for who in ("ve", "ana"):
            with mock.patch.object(webask.askq, "board_answer", side_effect=orch_base.OrchestratorError("no such question")) as took:
                self.assertEqual(self.say(who, webask.PATH, login="0" * 64, id="q1", choice=[], words="yes"), (401, {"error": "locked"}))
                took.assert_not_called()
        # this test runs below a job or a session, or not: her terminal server says so and nobody else
        with mock.patch.object(webask, "refusal", side_effect=AssertionError("the core looked itself")):
            st, doc = self.say("ana", webask.PATH, id="q1", choice=[], words="yes")
        self.assertIn(st, (403, 409))
        self.assertNotIn("looked itself", json.dumps(doc))

    def test_factory_board_a_stop_all_acts_in_the_home_of_who_asks(self):
        for who in ("ve", "ana"):
            seen = self.ask(who, webterm.CONTROL)
            self.assertEqual((seen[0], "orphans" in seen[1]), (200, True), who)
            self.assertEqual(self.ask(who, webterm.CONTROL, login="0" * 64), (401, {"error": "locked"}))
        with mock.patch.object(webterm, "route", side_effect=AssertionError("done in the core")):
            self.assertEqual(self.ask("ana", webterm.CONTROL)[0], 200)

    def test_factory_board_the_core_does_the_administrators_orders_alone(self):
        self.assertEqual(self.say("ve", webterm.CONTROL, login="0" * 64, action="person-pause", person="ana")[0], 401)
        self.assertEqual(self.say("ana", webterm.CONTROL, action="person-pause", person="ve")[0], 403)
        self.assertEqual(self.say("ana", webterm.CONTROL, action="share", slots=["ana=9"])[0], 400)
        self.assertEqual(self.say("ve", webterm.CONTROL, action="person-pause", person="ana", more=1)[0], 400)
        self.put.assert_not_called()
        self.assertEqual(self.say("ve", webterm.CONTROL, action="person-pause", person="ana"), (200, {"said": "done", "people": []}))
        self.put.assert_called_once_with("ana", True, by="ve")

    def test_factory_board_nobody_asks_a_terminal_server_through_the_board(self):
        for who in ("ve", "ana"):
            self.assertEqual(self.ask(who, boardvouch.PATH)[0], 404)
            self.assertEqual(self.ask(who, term_server.WAITING)[0], 404)

    def test_factory_board_a_question_is_answered_in_its_owners_home(self):
        """The core reads the copies in the store and writes nothing itself: the person's terminal server has the queue."""
        with mock.patch.object(webask, "refusal", return_value=None), mock.patch.object(webask, "take", return_value=(200, {"id": "Q3", "state": "answered"})) as took:
            self.assertEqual(self.say("ve", webask.PATH, id="Q3", choice=["yes"], words=""), (200, {"id": "Q3", "state": "answered"}))
            took.assert_called_once_with("ve", {"id": "Q3", "choice": ["yes"], "words": ""})
            took.return_value = 409, {"error": "Q3 was already answered. Nothing was sent.", "state": "taken"}
            self.assertEqual(self.say("ve", webask.PATH, id="Q3", choice=["yes"], words="")[0], 409)
            took.reset_mock()
            self.assertEqual(self.say("ve", webask.PATH, login="0" * 64, id="Q3", choice=["yes"], words="")[0], 401)
            self.assertEqual(self.say("ve", webask.PATH, id="Q3", choice="yes")[0], 400)
            took.assert_not_called()

    def test_factory_board_the_core_shows_a_persons_questions_from_the_store(self):
        from ccbridge import askq, store_kv
        q = {"id": "Q3", "state": "open", "text": "Which way?", "asked_by": "ana:app:x", "options": [{"label": "left"}, {"label": "right"}]}
        rows = {"ana/askq/Q3": q, "ana/askq/Q12": dict(q, id="Q12"), "ana/askq/Q4": dict(q, id="Q4", state="answered"), "ana/askq/Q5": dict(q, id="Q9"),
                "ana/askq/Q6": "damaged"}
        with mock.patch.object(store_kv, "under", side_effect=lambda b: {k: v for k, v in rows.items() if k.startswith(b)}), \
                mock.patch.object(askq, "every", side_effect=AssertionError("the core looked into a home")):
            self.assertEqual([r["id"] for r in webask.Asks("ana").rows], ["Q3", "Q12"])
            self.assertEqual(webask.Asks("ve").rows, [])

    def test_factory_board_an_approval_is_believed_from_the_administrators_own_window_alone(self):
        """The core has no logins: the administrator's terminal server says whether login and process are that window."""
        import os
        doc = {"what": "host:infra", "version": "a" * 40}
        put = mock.Mock(return_value=True)
        with mock.patch.object(webask, "refusal", return_value=None), mock.patch.object(webapproval.store_approvals, "put", put), \
                mock.patch.object(webapproval.approvals, "item", return_value={"at": None}), mock.patch.object(webapproval.approvals, "patch", return_value=("", False)), \
                mock.patch.object(webapproval, "_go_on"):
            window = termauth.new_login(accounts=True, window=os.getpid())
            for who, login, want in (("ve", "0" * 64, 401), ("ve", True, 403), ("ana", True, 403), ("ana", window, 401),
                                     ("ve", termauth.new_login(accounts=True, window=os.getppid()), 403)):
                self.assertEqual(self.say(who, webapproval.PATH, login=login, **doc)[0], want, (who, want))
            real = boardvouch.here
            with mock.patch.object(boardvouch, "here", lambda h, person, head=False: webterm.send_json(h, 200, {"good": person}, head, store=True)):
                self.assertEqual(self.say("ve", webapproval.PATH, login=window, **doc)[0], 503)       # a terminal server that does not know the question
            self.assertIs(boardvouch.here, real)
            put.assert_not_called()
            self.assertEqual(self.say("ve", webapproval.PATH, login=window, **doc)[0], 200)
            put.assert_called_once_with("host:infra", "a" * 40, "ve")
        for who, login, want in (("ve", True, 200), ("ana", True, 200), ("ve", "0" * 64, 401)):
            self.assertEqual(self.ask(who, webapproval.PATH, login=login)[0], want)
