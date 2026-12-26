"""`products.sh secret` with a stand-in kubectl: the values go through pipes only, never into a file or an argument."""
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_products_place_chart import PLACE

VALUE = "open-value-4711"
KUBECTL = r"""
echo "$*" >> "$T/log"
find "$TMPDIR" -type f >> "$T/seen"
case "$*" in
    *"get namespace"*) echo true ;;
    *"create secret"*) [ ! -e "$T/no-create" ] || exit 1
        for word; do case "$word" in --from-env-file=*) cat "${word#*=}" ;; esac; done ;;
    *"apply -f -"*) cat > "$T/applied"; [ ! -e "$T/no-apply" ] ;;
esac
"""


@unittest.skipUnless(os.uname().sysname == "Linux", "products.sh runs on the Linux machine of the cluster")
class TestSecret(unittest.TestCase):
    def secret(self, name="keys", refuse="", over_socket=False):
        """(exit code, said, what was applied) of `secret two NAME`; nothing may be left or shown, whatever happens."""
        with tempfile.TemporaryDirectory() as scratch:
            top = Path(scratch)
            for folder in ("bin", "tmp"):
                (top / folder).mkdir()
            if refuse:
                (top / refuse).write_text("")
            (top / "bin" / "kubectl").write_text("#!/bin/bash\n" + KUBECTL)
            (top / "bin" / "kubectl").chmod(0o755)
            ours, theirs = socket.socketpair() if over_socket else (None, subprocess.PIPE)
            run = subprocess.Popen(["bash", str(PLACE / "products.sh"), "secret", "two", name], stdin=theirs,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env={"PATH": "%s/bin:%s" % (top, os.environ["PATH"]), "HOME": scratch, "T": scratch,
                                        "TMPDIR": str(top / "tmp"), "LC_ALL": "C"})
            lines = ("KEY=%s\n" % VALUE).encode()
            if over_socket:
                theirs.close()
                ours.sendall(lines)
                ours.close()
                lines = None
            said = run.communicate(lines, timeout=30)[0].decode()
            self.assertEqual([], list((top / "tmp").iterdir()), "something is left in the temporary folder")
            self.assertEqual("", (top / "seen").read_text(), "the values were in a file meanwhile")
            self.assertNotIn(VALUE, (top / "log").read_text() + said)
            applied = top / "applied"
            return run.returncode, said, applied.read_text() if applied.exists() else None

    def test_products_place_secret_is_set_and_leaves_nothing(self):
        for over_socket in (False, True):                  # `ssh machine products.sh secret ...` hands over a socket
            with self.subTest(over_socket=over_socket):
                code, said, applied = self.secret(over_socket=over_socket)
                self.assertEqual((0, "KEY=%s\n" % VALUE), (code, applied), said)
                self.assertIn("secret keys is set", said)

    def test_products_place_secret_a_refusal_is_told(self):
        for refuse in ("no-create", "no-apply"):
            with self.subTest(refuse=refuse):
                code, said, _applied = self.secret(refuse=refuse)
                self.assertNotEqual(0, code)
                self.assertNotIn("is set", said)
        code, said, applied = self.secret(name="db")
        self.assertEqual((1, None), (code, applied))
        self.assertIn("belongs to the database", said)


if __name__ == "__main__":
    unittest.main()
