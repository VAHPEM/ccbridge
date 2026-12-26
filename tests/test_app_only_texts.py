# -*- coding: utf-8 -*-
"""The board is only in the app (docs/design/APP-ONLY.md): no text and no source file brings back its old address, the commands
that opened a browser or let a phone in, or the phone's page. `test_no_tcp.py` looks at the listeners themselves. The tests are
not read here: they name the old words to say that they are gone."""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KINDS = {".md", ".py", ".js", ".css", ".html", ".json", ".sh", ".toml", ".txt", ".yaml", ".yml", ""}
# what it is -> how a file would name it
GONE = {
    "address": r"\b8765\b|\bgraph_port\b|CCBRIDGE_GRAPH_PORT|\bserver_url\b|\bboard_link\b"
               r"|(?:127\.0\.0\.1|localhost)[^\s`]*/#/|/#/terminal\?k=",
    "term open": r"\bterm[ \n]+open\b",
    "remote": r"\bccbridge[ \n]+remote\b|\bremote_host\b|\b(?:cli_remote|webremote)\b|/remote/pair|/api/remote/",
    "device": r"\bccbridge[ \n]+device\b|\btermdevice\b|/api/term/devices\b|\bdevices\.js\b",
    "phone page": r"\bphone-remote\b|\bmobile\.css\b|\bterm_touch\b|\bmanifest\.webmanifest\b|\bapple-touch-icon\b",
    "browser login": r"\bX-CCB-Token\b|\bccb_term_|/api/term/(?:token|login)\b|\blogin[ \n]+cookie\b",
}
# file, or folder with a / at its end -> why it may
MAY = {
    "docs/LESSONS.md": "history: what went wrong while the board was a web page",
    "docs/design/APP-ONLY.md": "the design itself: it says what goes",
    "deploy/products/": "pages of other programs, with their own addresses and their own way in",
}
# (file, what it is): only this many times, and why
FEW = {
    ("ccbridge/config.py", "address"): (1, "GONE: an old config.json that has the setting is read, and the setting ignored"),
    ("ccbridge/config.py", "remote"): (1, "the same line"),
}


def files():
    """The repository's own files, new ones too; not the tests, other people's code or what a run puts there."""
    out = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, check=True)
    for name in sorted(set(out.stdout.decode().split("\0")) - {""}):
        p = ROOT / name
        if name.startswith("tests/") or "/vendor/" in name or ".beacon-bak" in name or p.suffix not in KINDS or not p.is_file():
            continue
        yield name, p


def hits(text):
    """{what it is: how often `text` names it}."""
    return {what: n for what, rx in GONE.items() if (n := len(re.findall(rx, text)))}


def faults(name, text):
    if any(name == m or m.endswith("/") and name.startswith(m) for m in MAY):
        return []
    return [f"{name}: {what} ({n} times)" for what, n in hits(text).items() if n > FEW.get((name, what), (0,))[0]]


class AppOnlyTexts(unittest.TestCase):
    def test_app_only_no_text_and_no_source_brings_the_web_back(self):
        seen, found = set(), []
        for name, p in files():
            seen.add(name)
            found += faults(name, p.read_text(encoding="utf-8", errors="replace"))
        self.assertEqual(found, [], "the board is only in the app: `ccbridge app`, `ccbridge app open <id>`")
        for must in ("README.md", "CLAUDE.md", "docs/desktop-app.md", ".claude/rules/board.md", "ccbridge/contract.py",
                     "ccbridge/orchestrator_rules/src/20-plan.md", "ccbridge/web/index.html", "bin/ccbridge"):
            self.assertIn(must, seen)
        self.assertNotIn("docs/phone-remote.md", seen)

    def test_app_only_exceptions_are_still_needed(self):
        texts = {name: p.read_text(encoding="utf-8", errors="replace") for name, p in files()}
        for m in ("docs/LESSONS.md", "docs/design/APP-ONLY.md"):
            self.assertTrue(hits(texts[m]), f"{m} names nothing old any more: take it off the list")
        for (name, what), (n, _) in FEW.items():
            self.assertEqual(hits(texts[name]).get(what, 0), n, (name, what))

    def test_app_only_each_word_is_found_in_a_text(self):
        for what, text in (
                ("address", "Open http://127.0.0.1:8765/ in Chrome."), ("address", "see http://localhost:9000/#/plans"),
                ("address", "set `graph_port`"), ("term open", "Run `ccbridge term open`."),
                ("term open", "run `ccbridge term\nopen` once"), ("remote", "`ccbridge remote setup`"),
                ("remote", "config `remote_host`"), ("device", "`ccbridge device approve`"),
                ("device", "POST /api/term/devices"), ("phone page", "`docs/phone-remote.md`"),
                ("phone page", "`mobile.css`"), ("browser login", "the header X-CCB-Token"),
                ("browser login", "needs the login\ncookie")):
            self.assertEqual(faults("README.md", text), [f"README.md: {what} (1 times)"], text)
        for text in ("a git remote", "`term logout`", "http://127.0.0.1:9090 (Prometheus)", "a device on the bus",
                     "a push to the phone (`ntfy_topic`)", "Claude in Chrome (`--chrome`)"):
            self.assertEqual(faults("README.md", text), [], text)


if __name__ == "__main__":
    unittest.main()
