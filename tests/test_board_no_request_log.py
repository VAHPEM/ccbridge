# -*- coding: utf-8 -*-
"""The board server writes no request log; an error still reaches its log: an answer of 500 or above, a request it cannot
read, a request thread that raises. Never a query string."""
import io
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_term_auth  # noqa: E402

from ccbridge import boardsock, webapi  # noqa: E402


class TestNoRequestLog(test_term_auth.ServerBase):
    def said(self, *paths, raw=None):
        log = io.StringIO()
        with mock.patch.object(sys, "stderr", log):
            for p in paths:
                self.req(p)
            if raw:
                s = boardsock.connect(timeout=30)
                s.sendall(raw)
                s.recv(4096)
                s.close()
            time.sleep(0.3)
        return log.getvalue()

    def test_answered_requests_leave_no_line(self):
        self.assertEqual(self.said("/", "/api/runs.json", "/nothing?k=secret", "/api/term/panes?repo=x"), "")

    def test_an_answer_of_500_is_logged_without_its_query(self):
        def broken(h, person, head=False):
            h.send_response(500)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return True
        with mock.patch.object(webapi, "route", broken):
            text = self.said("/api/runs.json?k=secret")
        self.assertIn('"GET /api/runs.json?- HTTP/1.1" 500', text)
        self.assertNotIn("secret", text)

    def test_a_handler_that_raises_is_logged(self):
        with mock.patch.object(webapi, "route", side_effect=RuntimeError("the page broke")):
            log = io.StringIO()
            with mock.patch.object(sys, "stderr", log):
                try:
                    self.req("/api/runs.json")
                except Exception:       # noqa: BLE001 - the connection ends without an answer
                    pass
                time.sleep(0.3)
        self.assertIn("the page broke", log.getvalue())

    def test_a_request_it_cannot_read_is_logged(self):
        self.assertIn("code 400", self.said(raw=b"GET /x?k=secret HTTP/9.9 extra\r\n\r\n"))


if __name__ == "__main__":
    import unittest
    unittest.main()
