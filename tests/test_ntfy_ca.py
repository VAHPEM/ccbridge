# -*- coding: utf-8 -*-
"""ntfy's SSL context always verifies; with no CA file / folder of Python's own it loads macOS's /etc/ssl/cert.pem;
`doctor` row only with a topic, no network, never the topic."""
import json
import os
import ssl
import tempfile
import unittest
from unittest import mock

from ccbridge import ntfy


def paths(cafile=None, capath=None):
    return ssl.DefaultVerifyPaths(cafile, capath, None, None, None, None)


class TestCa(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.dict(os.environ, {"CCBRIDGE_HOME": self.tmp.name})
        p.start(); self.addCleanup(p.stop)
        self.pem = os.path.join(self.tmp.name, "cert.pem")
        open(self.pem, "w").close()

    def use(self, vp, fallback=None):
        for p in (mock.patch.object(ntfy, "_verify_paths", lambda: vp),
                  mock.patch.object(ntfy, "FALLBACK_CA", fallback or self.pem)):
            p.start(); self.addCleanup(p.stop)

    def topic(self):
        with open(os.path.join(self.tmp.name, "config.json"), "w") as f:
            json.dump({"ntfy_topic": "ccb-secret-topic"}, f)

    def test_empty_default_paths_load_fallback(self):
        self.use(paths())
        self.assertEqual(ntfy.ca_source(), self.pem)
        with mock.patch.object(ssl.SSLContext, "load_verify_locations") as lv:
            ctx = ntfy.ssl_context()
        lv.assert_called_once_with(cafile=self.pem)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_empty_ca_folder_loads_fallback(self):
        d = os.path.join(self.tmp.name, "certs")
        os.mkdir(d)
        self.use(paths(capath=d))
        self.assertEqual(ntfy.ca_source(), self.pem)
        open(os.path.join(d, "a.pem"), "w").close()
        self.assertEqual(ntfy.ca_source(), "default")

    def test_python_own_ca_is_used(self):
        self.use(paths(cafile=self.pem), fallback="/nonexistent/cert.pem")
        self.assertEqual(ntfy.ca_source(), "default")
        with mock.patch.object(ssl.SSLContext, "load_verify_locations") as lv:
            ntfy.ssl_context()
        lv.assert_not_called()

    def test_no_ca_anywhere_is_still_verifying(self):
        self.use(paths(cafile="/nonexistent/x.pem"), fallback="/nonexistent/cert.pem")
        self.assertIsNone(ntfy.ca_source())
        ctx = ntfy.ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_open_passes_the_context(self):
        self.use(paths())
        with mock.patch("urllib.request.urlopen") as uo, mock.patch.object(ssl.SSLContext, "load_verify_locations"):
            ntfy._open("req", timeout=3)
        self.assertEqual(uo.call_args[1]["context"].verify_mode, ssl.CERT_REQUIRED)

    def test_doctor_row(self):
        self.use(paths())
        self.assertIsNone(ntfy.doctor_row())                 # no topic: no row
        self.topic()
        lvl, text = ntfy.doctor_row()
        self.assertEqual(lvl, "OK")
        self.assertNotIn("secret", text)
        self.use(paths(), fallback="/nonexistent/cert.pem")
        lvl, text = ntfy.doctor_row()
        self.assertEqual(lvl, "WARN")
        self.assertIn("cannot leave the Mac", text)
        self.assertNotIn("secret", text)


if __name__ == "__main__":
    unittest.main()
