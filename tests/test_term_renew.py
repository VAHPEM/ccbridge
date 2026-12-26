# -*- coding: utf-8 -*-
"""Sliding renewal of a login (`termauth.renew`, called by `webterm.route`), its negatives (fixed one-shot, expired,
revoked, a browser's old record, malformed) and what the locked Terminal says. Temp CCBRIDGE_HOME (never the real
~/.ccbridge), `/bin/cat` panes. Names: `test_renews_*`, `test_never_renews_*`, `test_text_*` (the checklist selects them)."""
import json
import os
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from term_helpers import ServerBase, TermBase

from ccbridge import boardsock, cli_parser, termauth

ROOT = Path(__file__).resolve().parent.parent
DAY = 24 * 3600


class Clock:
    """termauth's `time` module replaced: `now` is set by the test."""
    def __init__(self, now):
        self.now = now

    def __enter__(self):
        self.p = mock.patch.object(termauth, "time", types.SimpleNamespace(time=lambda: self.now))
        self.p.start()
        return self

    def __exit__(self, *a):
        self.p.stop()


def records():
    return termauth._logins()


def rec_of(value):
    return records().get(termauth._digest(value))


def file_id():
    st = os.stat(termauth.term_dir() / "logins.json")
    return st.st_ino, st.st_mtime_ns


class RenewUnit(TermBase):
    def setUp(self):
        super().setUp()
        self.t0 = 1_800_000_000.0
        with Clock(self.t0):
            self.value = termauth.new_login()

    def renew_at(self, now, value=None):
        with Clock(now):
            return termauth.renew(self.value if value is None else value)

    # ---- renewal
    def test_renews_at_exactly_renew_every_extends_exp(self):
        now = self.t0 + termauth.RENEW_EVERY                      # exp - now == MAX_AGE - RENEW_EVERY: due
        self.assertIs(self.renew_at(now), True)
        self.assertEqual(rec_of(self.value)["exp"], now + termauth.MAX_AGE)
        self.assertEqual(len(records()), 1)

    def test_renews_nothing_inside_the_window_no_write(self):
        before = file_id()
        for dt in (0, 1, DAY / 2, termauth.RENEW_EVERY - 1):
            self.assertFalse(self.renew_at(self.t0 + dt))
        self.assertEqual(file_id(), before)                        # no logins.json write per poll
        self.assertEqual(rec_of(self.value)["exp"], self.t0 + termauth.MAX_AGE)

    def test_renews_once_then_waits_another_day(self):
        n1 = self.t0 + 3 * DAY
        self.assertTrue(self.renew_at(n1))
        self.assertFalse(self.renew_at(n1 + 60))                  # just renewed: nothing again
        self.assertFalse(self.renew_at(n1 + termauth.RENEW_EVERY - 1))
        n2 = n1 + termauth.RENEW_EVERY
        self.assertTrue(self.renew_at(n2))
        self.assertEqual(rec_of(self.value)["exp"], n2 + termauth.MAX_AGE)

    def test_renews_until_the_last_second_keeps_working_past_max_age(self):
        now = self.t0
        for _ in range(40):                                        # 40 days of daily use: never locked
            now += DAY
            self.assertTrue(self.renew_at(now))
            with Clock(now + 1):
                self.assertTrue(termauth.still_valid(self.value))
        with Clock(self.t0 + termauth.MAX_AGE * 2):
            self.assertTrue(termauth.still_valid(self.value))

    def test_renews_unmarked_old_record(self):
        def old(doc):                                              # written before this change: no "fixed" key
            rec = doc[termauth._digest(self.value)]
            rec.pop("fixed", None)
            return doc
        termauth._logins(old)
        self.assertNotIn("fixed", rec_of(self.value))
        self.assertTrue(self.renew_at(self.t0 + 2 * DAY))

    def test_renews_explicit_fixed_false_record(self):
        termauth._logins(lambda d: {k: dict(v, fixed=False) for k, v in d.items()})
        self.assertTrue(self.renew_at(self.t0 + 2 * DAY))

    def test_renews_concurrently_idempotent(self):
        now = self.t0 + 5 * DAY
        out, errs = [], []

        def go():
            try:
                with mock.patch.object(termauth, "time", types.SimpleNamespace(time=lambda: now)):
                    out.append(termauth.renew(self.value))
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        with mock.patch.object(termauth, "time", types.SimpleNamespace(time=lambda: now)):
            ths = [threading.Thread(target=go) for _ in range(8)]
            for t in ths:
                t.start()
            for t in ths:
                t.join()
        self.assertEqual(errs, [])
        self.assertGreaterEqual(sum(1 for c in out if c), 1)
        self.assertEqual(list(records()), [termauth._digest(self.value)])
        self.assertEqual(rec_of(self.value)["exp"], now + termauth.MAX_AGE)

    def test_renews_keeps_other_records(self):
        with Clock(self.t0):
            other = termauth.new_login()
        self.assertTrue(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(rec_of(other)["exp"], self.t0 + termauth.MAX_AGE)

    def test_renews_best_effort_when_the_write_fails(self):
        real = termauth._logins

        def broken(change=None):
            if change:
                raise OSError("disk full")
            return real()
        with mock.patch.object(termauth, "_logins", broken):
            self.assertFalse(self.renew_at(self.t0 + 2 * DAY))   # no exception: the request is still answered
        self.assertEqual(rec_of(self.value)["exp"], self.t0 + termauth.MAX_AGE)

    # ---- never renewed
    def test_never_renews_fixed_ttl_login(self):
        with Clock(self.t0):
            v = termauth.new_login(ttl=termauth.MAX_AGE)   # even a long fixed one
        self.assertIs(rec_of(v)["fixed"], True)
        before = file_id()
        self.assertFalse(self.renew_at(self.t0 + 2 * DAY, value=v))
        self.assertEqual(rec_of(v)["exp"], self.t0 + termauth.MAX_AGE)
        self.assertEqual(file_id(), before)

    def test_never_renews_eureka_pane_login(self):
        from ccbridge import eureka_pane
        with Clock(self.t0):
            v = termauth.new_login(ttl=eureka_pane.LOGIN_TTL)   # eureka_pane's call
        self.assertIs(rec_of(v)["fixed"], True)
        self.assertFalse(self.renew_at(self.t0 + 60, value=v))
        self.assertEqual(rec_of(v)["exp"], self.t0 + eureka_pane.LOGIN_TTL)
        src = (ROOT / "ccbridge" / "eureka_pane.py").read_text()
        self.assertIn("termauth.new_login(ttl=LOGIN_TTL)", src)

    def test_never_renews_fixed_marker_any_non_false_value(self):
        termauth._logins(lambda d: {k: dict(v, fixed="no") for k, v in d.items()})
        self.assertFalse(self.renew_at(self.t0 + 2 * DAY))

    def test_never_renews_expired_record_nor_revives_it(self):
        exp = self.t0 + termauth.MAX_AGE
        self.assertFalse(self.renew_at(exp))                      # exp == now: expired
        self.assertFalse(self.renew_at(exp + 1))
        self.assertEqual(rec_of(self.value)["exp"], exp)

    def test_never_renews_revoked_logout(self):
        termauth.revoke_all()                                      # `ccbridge term logout`
        self.assertFalse(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(records(), {})                            # never creates a record

    def test_never_renews_revoked_one(self):
        termauth.revoke(self.value)
        self.assertFalse(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(records(), {})

    def test_never_renews_unknown_or_malformed_value(self):
        for v in ("f" * 64, "", 5, b"x", self.value.upper(), self.value + "0", "../x"):
            self.assertFalse(self.renew_at(self.t0 + 2 * DAY, value=v), v)
        with Clock(self.t0 + 2 * DAY):
            self.assertFalse(termauth.renew(None))
        self.assertEqual(len(records()), 1)

    def test_never_renews_malformed_records(self):
        dv = termauth._digest(self.value)
        good = dict(rec_of(self.value))
        bad = [dict(good, exp=None), dict(good, exp="9e99"), dict(good, exp=True), {k: v for k, v in good.items()
               if k != "exp"}, {}]
        for b in bad:
            termauth._logins(lambda d, b=b: {dv: b})
            self.assertFalse(self.renew_at(self.t0 + 2 * DAY), b)
            self.assertEqual(records(), {dv: b})                   # left as it was, never repaired into a login
        for b in (dict(good, port=8765), "not a dict", None, []):  # a browser's, or none at all: dropped when read
            termauth._logins(lambda d, b=b: {dv: b})
            self.assertFalse(self.renew_at(self.t0 + 2 * DAY), b)
            self.assertEqual(records(), {})


class RenewServer(ServerBase):
    """The board server: a request with a login renews it."""

    def age(self, seconds):
        """Every record's exp moved `seconds` into the past (as if logged in that long ago)."""
        termauth._logins(lambda d: {k: dict(v, exp=v["exp"] - seconds) for k, v in d.items()})
        return rec_of(self.login)["exp"]

    def panes(self, login=None):
        return self.req(f"/api/term/panes?repo={self.key}", headers={boardsock.LOGIN: login or self.login})[0]

    def test_renews_on_a_poll_and_then_not_until_the_next_day(self):
        old = self.age(DAY + 5)
        self.assertEqual(self.panes(), 200)
        self.assertGreater(rec_of(self.login)["exp"], old + DAY)
        before = file_id()
        for _ in range(3):
            self.assertEqual(self.panes(), 200)
        self.assertEqual(file_id(), before)

    def test_renews_on_an_answer_that_is_an_error(self):
        old = self.age(2 * DAY)
        st, _, _ = self.req("/api/term/panes?repo=nope&pane=1", headers=self.auth())
        self.assertGreaterEqual(st, 400)
        self.assertGreater(rec_of(self.login)["exp"], old + DAY)

    def test_never_renews_after_logout_on_the_server(self):
        self.age(2 * DAY)
        termauth.revoke_all()
        self.assertEqual(self.panes(), 401)
        self.assertEqual(records(), {})

    def test_never_renews_public_repo_list_or_with_another_login(self):
        old = self.age(2 * DAY)
        self.assertEqual(self.req("/api/term/repos", headers=self.auth())[0], 200)
        self.assertEqual(self.panes("0" * 64), 401)
        self.assertEqual(rec_of(self.login)["exp"], old)

    def test_never_renews_fixed_login_on_the_server(self):
        self.login = termauth.new_login(ttl=termauth.MAX_AGE)
        old = self.age(2 * DAY)
        self.assertEqual(self.panes(), 200)
        self.assertEqual(rec_of(self.login)["exp"], old)


class Texts(unittest.TestCase):
    def test_text_max_age_30_days_renew_every_24h(self):
        self.assertEqual(termauth.MAX_AGE, 30 * 24 * 3600)
        self.assertEqual(termauth.RENEW_EVERY, 24 * 3600)

    def test_text_command_line_offers_no_open(self):
        p = cli_parser.build_parser()
        sub = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction")
        self.assertEqual({"device", "remote"} & set(sub.choices), set())
        tsub = next(a for a in sub.choices["term"]._actions if a.__class__.__name__ == "_SubParsersAction")
        self.assertNotIn("open", tsub.choices)
        self.assertIn("logout", tsub.choices)

    def test_text_locked_terminal_says_what_to_do(self):
        from test_web_terminal import run_node
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", locked: true});
          await t.settle();
          const box = t.page().byClass("tlocked")[0];
          return {text: txt(box), commands: box.byClass("tcmd").length};
        """)
        self.assertEqual(out, {"commands": 0, "text": "The terminal is locked. Press F5 to log in again. If that does not "
                                                      "help, close the window and open it again."})

    def test_text_terminal_page_makes_no_html(self):
        js = "".join((ROOT / "ccbridge" / "web" / n).read_text() for n in ("term_base.js", "term.js"))
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("eval(", js)


if __name__ == "__main__":
    unittest.main()
