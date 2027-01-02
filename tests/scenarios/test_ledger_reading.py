# -*- coding: utf-8 -*-
"""The helpers for reading (docs/core/spec/ledger.md, "Helpers for reading")."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import folder  # noqa: E402
from marks import checks  # noqa: E402

MB = 1000 * 1000


def whole(said):
    """The path of the whole output, as the cut one names it."""
    return re.search(r"whole: (/\S+)", said).group(1)


@checks("LEDG-46")
def test_a_long_output_is_cut_and_kept_whole_with_the_exit_code():
    with world.World(store=False) as w:
        r = w.cc("read", "--", "sh", "-c", "seq -f 'line %g' 1000; exit 7", code=7)
        assert len(r.out.splitlines()) < 60 and "line 1000" in r.out and "line 500\n" not in r.out, r.out
        assert w.path(whole(r.out)).read_text() == "".join(f"line {n}\n" for n in range(1, 1001))
        r = w.cc("read", "--", "sh", "-c", "seq -f 'line %g' 60; exit 3", code=3)
        assert all(f"line {n}\n" in r.out for n in range(1, 61)), r.out


@checks("LEDG-47")
def test_a_huge_output_keeps_its_beginning_and_its_end():
    with world.World(store=False) as w:
        r = w.cc("read", "--", "sh", "-c", "echo first; yes 1234567 | head -c 100000000; echo last")
        kept = w.path(whole(r.out)).read_bytes()
        assert 49 * MB < len(kept) <= 50 * MB + 200, len(kept)
        assert kept.startswith(b"first\n") and kept.endswith(b"last\n")
        assert re.search(r"\d{8} bytes between them were left out", r.out) and b"left out" in kept, r.out


@checks("LEDG-47")
def test_a_job_keeps_its_newest_fifty_outputs():
    with world.World() as w:
        script = (f"for n in $(seq 1 54); do {w.tree}/bin/ccbridge read -- seq $n 2000 > said.txt 2>&1 || exit 1; done\n"
                  "at=$(sed -n 's/.*whole: //p' said.txt); head -qn 1 $(dirname $at)/*.txt > kept.txt")       # only the worker sees that folder
        t, _ = w.new("Alpha", "--worktree", "yes", env={"FAKE_BEACON_SESSIONS": json.dumps([script])})
        w.working(t)
        first = sorted(int(x) for x in w.path(folder(w, t) + "/kept.txt").read_text().split())
        assert first == list(range(5, 55)), first


MODEL = """import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        open(sys.argv[1], "a").write(self.path + chr(10))
        self.send_error(500)
    do_POST = do_GET
http.server.HTTPServer(("127.0.0.1", 8377), H).serve_forever()
"""


@checks("LEDG-48")
def test_find_is_refused_for_untrusted_work_before_it_asks_a_model():
    with world.World(config={"max_parallel": 9}) as w:
        asked = f"{world.TOP}/asked.txt"
        w.spawn(["python3", w.write(f"{world.TOP}/model.py", MODEL), asked], f"{world.TOP}/model.log")
        w.settings(support_model_url="http://127.0.0.1:8377", support_model_name="helper")
        script = f"{w.tree}/bin/ccbridge find 'where is the door' > said.txt 2>&1; echo \"code $?\" >> said.txt"
        for title, options in (("Alpha", ["--untrusted", "web pages", "--no-mast", "--why", "no such plugin here"]), ("Beta", [])):
            t, _ = w.new(title, "--worktree", "yes", *options, env={"FAKE_BEACON_SESSIONS": json.dumps([script])})
            w.working(t)
            said = w.path(folder(w, t) + "/said.txt").read_text()
            if options:
                assert said.endswith("code 2\n") and "refused" in said, said
            assert w.path(asked).exists() == (not options), f"{title}: {said}"       # the second shows that a call would be seen
