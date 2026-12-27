# -*- coding: utf-8 -*-
"""What `termhook` prints for Claude when a turn begins (UserPromptSubmit) and after a compaction (SessionStart `compact`): Ve's answers that
the pane has not taken yet (docs/ARCHITECTURE.md "Questions during a run"). Loaded by its path (`-I`), so nothing of ccbridge at the top.

`told(d)` reads the queue's files first: without an unread answer in this home that is all it costs. Whose an answer is follows its plan, so a
child process with a time limit asks ccbridge (`askq_wait.whole`). When that fails, the pane is told the ids it asked itself. Never raises."""
import json
import os
import re
import select
import signal
import time

LIMIT_S = 4.0                          # Claude Code gives the hook 10 s; the prompt waits for it
MOST = 7000                            # characters: Claude Code cuts a hook's context at 10,000
_QID = re.compile(r"(Q[1-9]\d{0,8})\.json")


def _json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _answered(d):
    """{id: entry} of every answered question in the home of pane dir `d`."""
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(str(d)))), "askq")
    try:
        ids = sorted((m[1] for m in map(_QID.fullmatch, os.listdir(root)) if m), key=lambda q: int(q[1:]))
    except OSError:
        return {}
    docs = {q: _json(os.path.join(root, q + ".json")) for q in ids}
    return {q: e for q, e in docs.items() if e.get("state") == "answered"}


def _ask(d):
    """`askq_wait.whole` from a forked child, None when it failed or took too long."""
    r, w = os.pipe()
    pid = os.fork()
    if not pid:
        try:
            os.close(r)
            import importlib.util
            at = os.path.join(os.path.dirname(os.path.abspath(__file__)), "termasleep.py")
            spec = importlib.util.spec_from_file_location("ccbridge_termasleep", at)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod._package()
            from ccbridge import askq_wait
            out = b"=" + askq_wait.whole(d, MOST).encode("utf-8", "replace")
            while out:
                out = out[os.write(w, out):]
        except BaseException:  # noqa: BLE001 - no answer: the parent says the ids
            pass
        finally:
            os._exit(0)
    os.close(w)
    got, until = b"", time.monotonic() + LIMIT_S
    try:
        while select.select([r], [], [], max(0.0, until - time.monotonic()))[0]:
            part = os.read(r, 65536)
            if not part:
                return got[1:].decode("utf-8", "replace") if got else None
            got += part
        return None
    finally:
        os.close(r)
        os.kill(pid, signal.SIGKILL)               # not reaped yet: surely the child
        os.waitpid(pid, 0)


def told(d, _payload=None):
    """The text for Claude, "" without an unread answer of this pane."""
    try:
        found = _answered(d)
        started = _json(os.path.join(str(d), "started.json")) if found else {}
        n, repo = started.get("pane"), started.get("repo")
        if type(n) is not int or not 1 <= n <= 6 or not isinstance(repo, str):
            return ""
        text = _ask(d)
        if text is None:
            me = f"{os.path.basename(os.path.realpath(repo))}/p{n}"
            mine = [q for q, e in found.items() if str(e.get("asked_by") or "").rpartition(":")[2] == me]
            text = f"[ccbridge] Ve has answered {', '.join(mine)}: read each answer with `ccbridge ask take <id>`." if mine else ""
        return text
    except Exception:  # noqa: BLE001 - the hook never fails a turn
        return ""
