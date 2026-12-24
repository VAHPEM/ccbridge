# -*- coding: utf-8 -*-
"""Sliding renewal of the Terminal login cookie (`termauth.renew`, wired in `webterm.route` / `send_json`), its
negatives (fixed one-shot, expired, revoked, rotated, other port, malformed), the 30-day lifetime in every text and
the lock page's command (`termauth.open_cmd`, the 401's "open"). Temp CCBRIDGE_HOME (never the real ~/.ccbridge),
`/bin/cat` panes. Names: `test_renews_*`, `test_never_renews_*`, `test_text_*` (the checklist selects them)."""
import json
import os
import re
import subprocess
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from a_shell import NAME, SHELL
from term_helpers import ServerBase, TermBase

from ccbridge import cli_parser, termauth

ROOT = Path(__file__).resolve().parent.parent
PORT = 9000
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
        self.secret = termauth.ensure_secret()
        self.t0 = 1_800_000_000.0
        with Clock(self.t0):
            self.value = termauth.new_login(PORT, self.secret)

    def renew_at(self, now, value=None, port=PORT):
        with Clock(now):
            return termauth.renew(self.value if value is None else value, port)

    # ---- renewal
    def test_renews_at_exactly_renew_every_extends_exp_and_resends_same_cookie(self):
        now = self.t0 + termauth.RENEW_EVERY                      # exp - now == MAX_AGE - RENEW_EVERY: due
        got = self.renew_at(now)
        self.assertEqual(got, f"ccb_term_{PORT}={self.value}; HttpOnly; SameSite=Strict; Path=/api/term; "
                              f"Max-Age={termauth.MAX_AGE}")
        self.assertEqual(rec_of(self.value)["exp"], now + termauth.MAX_AGE)
        self.assertEqual(len(records()), 1)

    def test_renews_nothing_inside_the_window_no_write(self):
        before = file_id()
        for dt in (0, 1, DAY / 2, termauth.RENEW_EVERY - 1):
            self.assertIsNone(self.renew_at(self.t0 + dt))
        self.assertEqual(file_id(), before)                        # no logins.json write per poll
        self.assertEqual(rec_of(self.value)["exp"], self.t0 + termauth.MAX_AGE)

    def test_renews_once_then_waits_another_day(self):
        n1 = self.t0 + 3 * DAY
        self.assertIsNotNone(self.renew_at(n1))
        self.assertIsNone(self.renew_at(n1 + 60))                  # just renewed: nothing again
        self.assertIsNone(self.renew_at(n1 + termauth.RENEW_EVERY - 1))
        n2 = n1 + termauth.RENEW_EVERY
        self.assertIsNotNone(self.renew_at(n2))
        self.assertEqual(rec_of(self.value)["exp"], n2 + termauth.MAX_AGE)

    def test_renews_until_the_last_second_keeps_working_past_max_age(self):
        now = self.t0
        for _ in range(40):                                        # 40 days of daily use: never locked
            now += DAY
            self.assertIsNotNone(self.renew_at(now))
            with Clock(now + 1):
                self.assertTrue(termauth.still_valid(self.value, PORT))
        with Clock(self.t0 + termauth.MAX_AGE * 2):
            self.assertTrue(termauth.still_valid(self.value, PORT))

    def test_renews_unmarked_old_record(self):
        def old(doc):                                              # written before this change: no "fixed" key
            rec = doc[termauth._digest(self.value)]
            rec.pop("fixed", None)
            return doc
        termauth._logins(old)
        self.assertNotIn("fixed", rec_of(self.value))
        self.assertIsNotNone(self.renew_at(self.t0 + 2 * DAY))

    def test_renews_explicit_fixed_false_record(self):
        termauth._logins(lambda d: {k: dict(v, fixed=False) for k, v in d.items()})
        self.assertIsNotNone(self.renew_at(self.t0 + 2 * DAY))

    def test_renews_concurrently_idempotent(self):
        now = self.t0 + 5 * DAY
        out, errs = [], []

        def go():
            try:
                with mock.patch.object(termauth, "time", types.SimpleNamespace(time=lambda: now)):
                    out.append(termauth.renew(self.value, PORT))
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
        self.assertTrue(all(c is None or self.value in c for c in out))
        self.assertEqual(list(records()), [termauth._digest(self.value)])
        self.assertEqual(rec_of(self.value)["exp"], now + termauth.MAX_AGE)

    def test_renews_keeps_other_records(self):
        with Clock(self.t0):
            other = termauth.new_login(PORT, self.secret)
        self.assertIsNotNone(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(rec_of(other)["exp"], self.t0 + termauth.MAX_AGE)

    def test_renews_best_effort_when_the_write_fails(self):
        real = termauth._logins

        def broken(change=None):
            if change:
                raise OSError("disk full")
            return real()
        with mock.patch.object(termauth, "_logins", broken):
            self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))   # no exception: the request is still answered
        self.assertEqual(rec_of(self.value)["exp"], self.t0 + termauth.MAX_AGE)

    # ---- never renewed
    def test_never_renews_fixed_ttl_login(self):
        with Clock(self.t0):
            v = termauth.new_login(PORT, self.secret, ttl=termauth.MAX_AGE)   # even a long fixed one
        self.assertIs(rec_of(v)["fixed"], True)
        before = file_id()
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY, value=v))
        self.assertEqual(rec_of(v)["exp"], self.t0 + termauth.MAX_AGE)
        self.assertEqual(file_id(), before)

    def test_never_renews_eureka_pane_login(self):
        from ccbridge import eureka_pane
        with Clock(self.t0):
            v = termauth.new_login(PORT, self.secret, ttl=eureka_pane.LOGIN_TTL)   # eureka_pane._post's call
        self.assertIs(rec_of(v)["fixed"], True)
        self.assertIsNone(self.renew_at(self.t0 + 60, value=v))
        self.assertEqual(rec_of(v)["exp"], self.t0 + eureka_pane.LOGIN_TTL)
        src = (ROOT / "ccbridge" / "eureka_pane.py").read_text()
        self.assertIn("termauth.new_login(port, termauth.ensure_secret(), ttl=LOGIN_TTL)", src)

    def test_never_renews_fixed_marker_any_non_false_value(self):
        termauth._logins(lambda d: {k: dict(v, fixed="no") for k, v in d.items()})
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))

    def test_never_renews_expired_record_nor_revives_it(self):
        exp = self.t0 + termauth.MAX_AGE
        self.assertIsNone(self.renew_at(exp))                      # exp == now: expired
        self.assertIsNone(self.renew_at(exp + 1))
        self.assertEqual(rec_of(self.value)["exp"], exp)

    def test_never_renews_revoked_logout(self):
        termauth.revoke_all()                                      # `ccbridge term logout`
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(records(), {})                            # never creates a record

    def test_never_renews_revoked_one(self):
        termauth.revoke(self.value)
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(records(), {})

    def test_never_renews_after_rotate(self):
        termauth.rotate()
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(records(), {})

    def test_never_renews_record_of_an_older_secret(self):
        old = self.secret
        termauth._write_new(termauth.secret_path(), "e" * 64, replace=True)   # secret changed, records kept
        self.assertNotEqual(termauth.read_secret(), old)
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))
        self.assertEqual(rec_of(self.value)["exp"], self.t0 + termauth.MAX_AGE)

    def test_never_renews_without_secret_file(self):
        os.unlink(termauth.secret_path())
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY))

    def test_never_renews_other_port(self):
        self.assertIsNone(self.renew_at(self.t0 + 2 * DAY, port=PORT + 1))
        self.assertEqual(rec_of(self.value)["exp"], self.t0 + termauth.MAX_AGE)

    def test_never_renews_unknown_or_malformed_value(self):
        for v in ("f" * 64, "", 5, b"x", self.value.upper(), self.value + "0", "../x"):
            self.assertIsNone(self.renew_at(self.t0 + 2 * DAY, value=v), v)
        with Clock(self.t0 + 2 * DAY):
            self.assertIsNone(termauth.renew(None, PORT))
        self.assertEqual(len(records()), 1)

    def test_never_renews_malformed_records(self):
        dv = termauth._digest(self.value)
        good = dict(rec_of(self.value))
        bad = [dict(good, exp=None), dict(good, exp="9e99"), dict(good, exp=True), {k: v for k, v in good.items()
               if k != "exp"}, {k: v for k, v in good.items() if k != "fp"}, dict(good, fp=None),
               dict(good, port=str(PORT)), dict(good, port=None), "not a dict", None, []]
        for b in bad:
            termauth._logins(lambda d, b=b: {dv: b})
            self.assertIsNone(self.renew_at(self.t0 + 2 * DAY), b)
            self.assertEqual(records(), {dv: b})                   # left as it was, never repaired into a login


class RenewServer(ServerBase):
    """The board server: an authenticated `/api/term/*` answer carries the renewal's Set-Cookie."""

    def age(self, seconds):
        """Every record's exp moved `seconds` into the past (as if logged in that long ago)."""
        termauth._logins(lambda d: {k: dict(v, exp=v["exp"] - seconds) for k, v in d.items()})

    def login(self):
        st, h, _ = self.req("/api/term/login", "POST", headers={"Origin": self.origin}, body={"secret": self.secret})
        self.assertEqual(st, 200)
        self.cookie = h["set-cookie"].split(";", 1)[0]
        return h["set-cookie"]

    def test_renews_panes_poll_resends_login_cookie_identically(self):
        at_login = self.login()
        self.age(DAY + 5)
        st, h, _ = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 200)
        self.assertEqual(h.get("set-cookie"), at_login)            # same name, value and attributes
        st, h, _ = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertNotIn("set-cookie", h)                          # renewed: nothing until the next day

    def test_renews_token_request_too(self):
        at_login = self.login()
        self.age(2 * DAY)
        st, h, _ = self.req("/api/term/token", headers=self.auth())
        self.assertEqual((st, h.get("set-cookie")), (200, at_login))

    def test_renews_nothing_on_a_fresh_login_poll(self):
        self.login()
        before = file_id()
        for _ in range(3):
            st, h, _ = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
            self.assertEqual(st, 200)
            self.assertNotIn("set-cookie", h)
        self.assertEqual(file_id(), before)

    def test_renews_on_an_answer_that_is_an_error(self):
        at_login = self.login()
        self.age(2 * DAY)
        st, h, _ = self.req("/api/term/panes?repo=nope&pane=1", headers=self.auth(**{"X-CCB-Token": "0" * 64}))
        self.assertEqual(st, 403)                                  # bad token: still a logged-in browser's answer
        self.assertEqual(h.get("set-cookie"), at_login)

    def test_never_renews_after_logout_on_the_server(self):
        self.login()
        self.age(2 * DAY)
        termauth.revoke_all()
        st, h, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth())
        self.assertEqual(st, 401)
        self.assertNotIn("set-cookie", h)
        self.assertEqual(records(), {})

    def test_never_renews_public_repo_list_or_without_cookie(self):
        self.login()
        self.age(2 * DAY)
        st, h, _ = self.req("/api/term/repos", headers={"Cookie": self.cookie, "Origin": self.origin})
        self.assertEqual(st, 200)
        self.assertNotIn("set-cookie", h)                          # the public list is not an authenticated request
        st, h, _ = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth(Cookie="x=1"))
        self.assertEqual(st, 401)
        self.assertNotIn("set-cookie", h)

    def test_never_renews_fixed_login_on_the_server(self):
        port = self.port
        self.cookie = f"{termauth.cookie_name(port)}={termauth.new_login(port, self.secret, ttl=termauth.MAX_AGE)}"
        termauth._logins(lambda d: {k: (dict(v, exp=v["exp"] - 2 * DAY) if v.get("fixed") else v)
                                    for k, v in d.items()})
        st, h, _ = self.req("/api/term/token", headers=self.auth())
        self.assertEqual(st, 200)
        self.assertNotIn("set-cookie", h)

    def test_text_401_names_the_open_command_never_the_secret(self):
        st, h, body = self.req(f"/api/term/panes?repo={self.key}", headers=self.auth(Cookie="x=1"))
        self.assertEqual(st, 401)
        doc = json.loads(body)
        self.assertEqual(doc, {"error": "locked", "open": termauth.open_cmd()})
        self.assertNotIn(self.secret, body.decode())

    def test_text_login_cookie_max_age_30_days(self):
        self.assertIn("Max-Age=2592000", self.login())

    def test_renews_log_tab_request_too(self):
        """The Log tab (`/api/term/logs*`, weblogs.route, answered before webterm) renews like the Terminal tab."""
        at_login = self.login()
        self.age(2 * DAY)
        exp = rec_of(self.cookie.split("=", 1)[1])["exp"]
        st, h, _ = self.req("/api/term/logs", headers={"Cookie": self.cookie, "Origin": self.origin})
        self.assertEqual((st, h.get("set-cookie")), (200, at_login))
        self.assertGreater(rec_of(self.cookie.split("=", 1)[1])["exp"], exp)
        st, h, _ = self.req("/api/term/logs", headers={"Cookie": self.cookie, "Origin": self.origin})
        self.assertEqual(st, 200)
        self.assertNotIn("set-cookie", h)                          # renewed: nothing until the next day

    def test_renews_log_tab_304_due_carries_the_cookie_not_due_none(self):
        """A conditional Log tab answer (304, weblogs.send) carries a due renewal's Set-Cookie: no expiry drift."""
        at_login = self.login()
        hdr = {"Cookie": self.cookie, "Origin": self.origin}
        st, h, _ = self.req("/api/term/logs", headers=hdr)
        self.assertEqual(st, 200)
        self.assertNotIn("set-cookie", h)                          # just logged in: not due
        tag = h["etag"]
        st, h, _ = self.req("/api/term/logs", headers=dict(hdr, **{"If-None-Match": tag}))
        self.assertEqual(st, 304)
        self.assertNotIn("set-cookie", h)                          # not due: no Set-Cookie, no write
        self.age(2 * DAY)
        exp = rec_of(self.cookie.split("=", 1)[1])["exp"]
        st, h, _ = self.req("/api/term/logs", headers=dict(hdr, **{"If-None-Match": tag}))
        self.assertEqual((st, h.get("set-cookie")), (304, at_login))
        self.assertGreater(rec_of(self.cookie.split("=", 1)[1])["exp"], exp)
        st, h, _ = self.req("/api/term/logs", headers=dict(hdr, **{"If-None-Match": tag}))
        self.assertEqual(st, 304)
        self.assertNotIn("set-cookie", h)                          # renewed: nothing until the next day

    def test_renews_log_tab_gzip_answer_carries_the_cookie(self):
        """A gzipped Log tab answer (weblogs.send) carries a due renewal's Set-Cookie too."""
        from ccbridge import webcache
        at_login = self.login()
        self.age(2 * DAY)
        hdr = {"Cookie": self.cookie, "Origin": self.origin, "Accept-Encoding": "gzip"}
        with mock.patch.object(webcache, "GZIP_MIN", 1):
            st, h, _ = self.req("/api/term/logs", headers=hdr)
            self.assertEqual((st, h.get("content-encoding"), h.get("set-cookie")), (200, "gzip", at_login))
            st, h, _ = self.req("/api/term/logs", headers=hdr)
        self.assertEqual((st, h.get("content-encoding")), (200, "gzip"))
        self.assertNotIn("set-cookie", h)                          # renewed: nothing until the next day

    def test_never_renews_log_tab_without_login_or_bad_origin(self):
        self.login()
        self.age(2 * DAY)
        st, h, body = self.req("/api/term/logs", headers={"Cookie": "x=1", "Origin": self.origin})
        self.assertEqual(st, 401)
        self.assertNotIn("set-cookie", h)
        self.assertEqual(json.loads(body), {"error": "locked", "open": termauth.open_cmd()})
        st, h, _ = self.req("/api/term/logs", headers={"Cookie": self.cookie, "Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        self.assertNotIn("set-cookie", h)


class Texts(unittest.TestCase):
    def test_text_max_age_30_days_renew_every_24h(self):
        self.assertEqual(termauth.MAX_AGE, 30 * 24 * 3600)
        self.assertEqual(termauth.RENEW_EVERY, 24 * 3600)

    def test_text_no_7_day_cookie_left(self):
        pat = re.compile(r"7 days|7-day|7 d\b", re.I)
        doc = termauth.__doc__
        self.assertIn("(30 days)", doc)
        self.assertIn("the 30 days", doc)
        self.assertIsNone(pat.search(doc))
        help_src = (ROOT / "ccbridge" / "cli_parser.py").read_text()
        self.assertIn("a 30-day cookie per login, renewed while the tab is used", help_src)
        self.assertNotIn("7-day cookie", help_src)
        for f in ("README.md", "docs/ARCHITECTURE.md"):
            for line in (ROOT / f).read_text().splitlines():
                if re.search(r"cookie|ccb_term|Max-Age|MAX_AGE", line):
                    self.assertIsNone(pat.search(line), f"{f}: {line[:160]}")

    def test_text_cli_help_says_30_days(self):
        p = cli_parser.build_parser()
        sub = next(a for a in p._actions if a.__class__.__name__ == "_SubParsersAction")
        term = sub.choices["term"]
        tsub = next(a for a in term._actions if a.__class__.__name__ == "_SubParsersAction")
        helps = {c.dest: c.help for c in tsub._choices_actions}
        self.assertIn("30-day cookie", helps["open"])

    def test_text_lock_page_says_30_days_renewed(self):
        js = (ROOT / "ccbridge" / "web" / "term_base.js").read_text()
        m = re.search(r"const LOCKED = (.*?);\n", js, re.S)
        locked = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1)))
        self.assertIn("cookie (30 days, renewed while you use this tab)", locked)
        self.assertNotIn("7 days", locked)

    def test_text_readme_architecture_say_30_days(self):
        readme = (ROOT / "README.md").read_text()
        self.assertTrue("`Path=/api/term`, 30 days, renewed while the tab is used" in readme)
        self.assertTrue("(its cookie then lasts 30 days, renewed while the tab is used)" in readme)
        arch = (ROOT / "docs" / "ARCHITECTURE.md").read_text()
        self.assertTrue("Max-Age=MAX_AGE` (30 days)" in arch)
        self.assertTrue("cookie (`termauth`, 30 days, renewed" in arch)


NO_RC = ["-f"] if NAME == "zsh" else []       # bash and sh read no startup file for `-c`; their -f means no globbing


class OpenCmd(TermBase):
    def test_text_open_cmd_home_as_tilde(self):
        with mock.patch.dict(os.environ, {"HOME": str(ROOT.parent)}):
            self.assertEqual(termauth.open_cmd(), f"~/{ROOT.name}/bin/ccbridge term open")
        with mock.patch.dict(os.environ, {"HOME": str(ROOT.parent) + "/"}):
            self.assertEqual(termauth.open_cmd(), f"~/{ROOT.name}/bin/ccbridge term open")

    def test_text_open_cmd_outside_home_absolute(self):
        with mock.patch.dict(os.environ, {"HOME": "/nonexistent-home-x"}):
            self.assertEqual(termauth.open_cmd(), f"{ROOT / 'bin' / 'ccbridge'} term open")

    def test_text_open_cmd_falls_back_without_launcher(self):
        with mock.patch.object(termauth.Path, "is_file", lambda self: False):
            self.assertEqual(termauth.open_cmd(), "ccbridge term open")

    def test_text_open_cmd_runs_in_a_fresh_shell_without_ccbridge_on_path(self):
        """The shown command (with `~`) works in a plain shell whose PATH has no ccbridge: `--help` only, so no
        login is made and no ~/.ccbridge is touched (CCBRIDGE_HOME is the temp home anyway)."""
        with mock.patch.dict(os.environ, {"HOME": str(ROOT.parent)}):
            cmd = termauth.open_cmd()
        env = {"HOME": str(ROOT.parent), "PATH": "/usr/bin:/bin", "CCBRIDGE_HOME": os.environ["CCBRIDGE_HOME"]}
        self.assertNotEqual(subprocess.run([SHELL, *NO_RC, "-c", "command -v ccbridge"], env=env,
                                           capture_output=True).returncode, 0)
        p = subprocess.run([SHELL, *NO_RC, "-c", cmd + " --help"], env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        self.assertIn("--rotate", p.stdout)


class LockPage(unittest.TestCase):
    def test_text_lock_page_shows_and_copies_the_servers_command(self):
        from test_web_terminal import run_node
        out = run_node("""
          const one = async (openCmd) => {
            const t = await H.boot({hash: "#/terminal/mast", locked: true, openCmd});
            await t.settle();
            const box = t.page().byClass("tlocked")[0];
            box.byClass("tcopy")[0].click(); await t.settle();
            return {code: txt(box.byClass("tcmd")[0]), text: txt(box), copied: t.copied.slice()};
          };
          return {good: await one("~/ccbridge/bin/ccbridge term open"), bad: await one("rm -rf ~\\nccbridge term open"),
                  none: await one(undefined)};
        """)
        self.assertEqual(out["good"]["code"], "~/ccbridge/bin/ccbridge term open")
        self.assertEqual(out["good"]["copied"], ["~/ccbridge/bin/ccbridge term open"])
        self.assertIn("30 days, renewed while you use this tab", out["good"]["text"])
        self.assertEqual(out["bad"]["code"], "ccbridge term open")           # not a plain " term open" line: ignored
        self.assertEqual(out["none"]["code"], "ccbridge term open")
        self.assertEqual(out["none"]["copied"], ["ccbridge term open"])

    def test_text_lock_page_csp_self_no_inline_script(self):
        js = (ROOT / "ccbridge" / "web" / "term_base.js").read_text() + (ROOT / "ccbridge" / "web" / "term.js").read_text()
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("eval(", js)



def logs_node(body):
    """Run a JS body with L = logs.js's exports; the body's value is returned (JSON)."""
    from test_web_board import NODE
    script = "const L = require(%s);\nprocess.stdout.write(JSON.stringify((() => {\n%s\n})()));\n" % (
        json.dumps(str(ROOT / "ccbridge" / "web" / "logs.js")), body)
    p = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise AssertionError(p.stderr[-2000:])
    return json.loads(p.stdout)


class LogsText(unittest.TestCase):
    def test_text_logs_lock_names_the_servers_command(self):
        out = logs_node("""return [L.lockText({error: "locked", open: "~/ccbridge/bin/ccbridge term open"}),
          L.lockText({error: "locked"}), L.lockText(null), L.lockText({open: "rm -rf ~\\nccbridge term open"}),
          L.lockText({open: 7})];""")
        self.assertEqual(out[0], "Locked: log in on the Terminal tab first (~/ccbridge/bin/ccbridge term open).")
        fallback = "Locked: log in on the Terminal tab first (ccbridge term open)."
        self.assertEqual(out[1:], [fallback] * 4)

    def test_text_logs_lock_accepts_a_non_ascii_path_and_no_controls(self):
        good = "~/Tài liệu/ccbridge/bin/ccbridge term open"
        out = logs_node("""const ok = %s;
          return [L.lockText({open: ok}), L.lockText({open: "a\\u007f term open"}),
                  L.lockText({open: "a\\u0085 term open"}), L.lockText({open: "a\\tb term open"}),
                  L.lockText({open: "x".repeat(400) + " term open"}), L.lockText({open: "x".repeat(401) + " term open"})];
        """ % json.dumps(good))
        fallback = "Locked: log in on the Terminal tab first (ccbridge term open)."
        self.assertEqual(out[0], f"Locked: log in on the Terminal tab first ({good}).")
        self.assertEqual(out[1:4], [fallback] * 3)
        self.assertNotEqual(out[4], fallback)
        self.assertEqual(out[5], fallback)

    def test_text_logs_lock_page_and_log_tab_share_the_command_rule(self):
        base = (ROOT / "ccbridge" / "web" / "term_base.js").read_text(encoding="utf-8")
        logs = (ROOT / "ccbridge" / "web" / "logs.js").read_text(encoding="utf-8")
        rule = re.compile(r"const OPEN_RE = (/[^\n]*?/);")
        self.assertEqual(rule.search(base).group(1), rule.search(logs).group(1))
        self.assertNotIn("innerHTML", logs)

    def test_text_logs_terminal_lock_page_shows_a_non_ascii_path(self):
        from test_web_terminal import run_node
        good = "~/Tài liệu/ccbridge/bin/ccbridge term open"
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", locked: true, openCmd: %s});
          await t.settle();
          return txt(t.page().byClass("tlocked")[0].byClass("tcmd")[0]);
        """ % json.dumps(good))
        self.assertEqual(out, good)

    def test_text_logs_docstring_says_only_logout_rotate_bound_a_used_value(self):
        doc = " ".join(termauth.__doc__.split())
        self.assertIn("only logout / rotate bound it (the 30 days bound only an unused one)", doc)


if __name__ == "__main__":
    unittest.main()
