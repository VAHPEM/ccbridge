"""Fake beacon.ledger for ccbridge's tests: a JSON file at <run>/ledger.db with the same calls the
orchestrator helper makes. Mirrors the actor rule of the real ledger (HUMAN_ACTORS)."""
import contextlib
import fcntl
import functools
import json
import os
import re
import subprocess
import time

HUMAN_ACTORS = ("human", "orchestrator")
MIN_REASON = 8          # beacon's: a one-word reason is not a reason
# a subset of beacon's DEFAULT_CONFIG keys: set_config refuses any other
CONFIG_KEYS = ("verify_timeout", "problem_approval", "permission_mode", "soft_forced", "hard_forced",
               "max_lighthouse_calls", "max_decider_calls", "max_classifier_calls", "max_followup_calls",
               "max_session_context_tokens")


class LedgerError(Exception):
    pass


def load(run):
    with open(os.path.join(run, "ledger.db")) as fh:
        return json.load(fh)


def save(run, data):
    """Atomic, like beacon's sqlite transactions: a helper killed mid-write never leaves half a ledger."""
    path = os.path.join(run, "ledger.db")
    try:     # like beacon's nodes.updated_seq -> events.ts: when each problem's status last changed
        before = {p["id"]: p["status"] for p in load(run)["problems"]}
    except (OSError, ValueError, KeyError):
        before = {}
    for p in data.get("problems") or []:
        if before.get(p["id"]) != p["status"] or "updated_ts" not in p:
            p["updated_ts"] = time.time()
    with open(path + ".tmp", "w") as fh:
        json.dump(data, fh)
    os.replace(path + ".tmp", path)


@contextlib.contextmanager
def transaction(run):
    """Like beacon's sqlite transaction: one writer at a time from its read to its write (flock on ledger.lock), so
    the fake watch and a ledger helper writing at once never drop each other's changes."""
    with open(os.path.join(run, "ledger.lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _tx(method):
    """A Ledger op that writes: under `transaction`, on the ledger as it is now (read again inside the lock)."""
    @functools.wraps(method)
    def run(self, *a, **kw):
        if self._in_tx:
            return method(self, *a, **kw)
        with transaction(self.run):
            self._in_tx = True
            try:
                self.data = load(self.run)
                return method(self, *a, **kw)
            finally:
                self._in_tx = False
    return run


def _norm_title(title):
    """beacon's (ledger.py): lowercase, every non-alphanumeric character dropped."""
    return re.sub(r"[^0-9a-z]+", "", (title or "").lower())


def create(run, titles, config=None, workdir=None):
    """workdir: beacon init's --workdir (the ledger meta `workdir`: where a verify command runs)."""
    os.makedirs(run, exist_ok=True)
    save(run, {"workdir": workdir, "problems": [{"id": f"P{i}", "title": t, "status": "todo", "candidate": None, "verify_cmd": None,
                             "rationale": "", "source": "human"} for i, t in enumerate(titles, 1)],
               "questions": [], "events": [], "nodes": [], "config": dict(config or {})})


def _slow(var):
    """FAKE_ADD_SLEEP: seconds the call takes before it touches the ledger (a quick op that hangs on a locked
    ledger)."""
    if os.environ.get(var):
        time.sleep(float(os.environ[var]))


class Ledger:
    def __init__(self, run):
        self.run = run
        self._in_tx = False
        self.data = load(run)

    @classmethod
    def open(cls, run):
        return cls(run)

    def _save(self, actor, etype):
        self.data["events"].append({"actor": actor, "type": etype})
        save(self.run, self.data)

    def _human(self, actor):
        if actor not in HUMAN_ACTORS:
            raise LedgerError("only the human may do that")

    def problems(self):
        return list(self.data["problems"])

    def questions(self, status=None):
        return [q for q in self.data["questions"] if status is None or q["status"] == status]

    def verify_integrity(self):
        return True, "ok"

    def problem(self, pid):
        for p in self.data["problems"]:
            if p["id"] == pid:
                return p
        raise LedgerError(f"no node {pid}")

    @_tx
    def answer(self, qid, text, actor="human"):
        self._human(actor)
        for q in self.data["questions"]:
            if q["id"] == qid and q["status"] == "open":
                q.update(status="answered", answer=text)
                p = self.problem(q["node_id"])
                if p["status"] == "blocked":
                    p["status"] = "in_progress"
                self._save(actor, "answer")
                return {"reopened": [q["node_id"]]}
        raise LedgerError(f"no open question #{qid}")

    @_tx
    def verify(self, pid, accept, note="", actor="human"):
        self._human(actor)
        p = self.problem(pid)
        if p["status"] != "pending_verification":
            raise LedgerError(f"{pid} is {p['status']}, not pending_verification")
        p.update(status="done" if accept else "in_progress", reason=note or ("verified" if accept else "verification failed"))
        self._save(actor, "verify")
        return {}

    @_tx
    def pick(self, node, actor="human"):
        self._human(actor)
        self._save(actor, "pick")
        return {"id": node}

    @_tx
    def reopen(self, node, note="", actor="human"):
        self._human(actor)
        p = self.problem(node)
        p["status"] = "in_progress"
        self._save(actor, "reopen")
        return {}

    @_tx
    def add_node(self, parent, title, rationale="", kind=None, actor="worker"):
        if os.environ.get("FAKE_ADD_CRASH"):
            raise RuntimeError("fake helper crash")
        _slow("FAKE_ADD_SLEEP")
        nid = f"{parent}.S{len(self.data['nodes']) + 1}"
        self.data["nodes"].append({"id": nid, "parent": parent, "title": title, "source": actor, "status": "todo"})
        self._save(actor, "add_node")
        return nid

    def _node(self, nid):
        for n in self.data["nodes"]:
            if n["id"] == nid:
                return n
        raise LedgerError(f"no node {nid}")

    @_tx
    def start(self, nid, actor="worker"):
        n = self._node(nid)
        if n["status"] != "todo":
            raise LedgerError(f"{nid} is {n['status']}, not todo")
        n["status"] = "in_progress"
        self._save(actor, "start")
        return {"id": nid}

    @_tx
    def attach_evidence(self, nid, summary, ref="", content=None, kind="output", actor="worker"):
        ev = self.data.setdefault("evidence", [])
        dup = next((e["id"] for e in ev if e["content"] == content and content), None)
        eid = len(ev) + 1
        ev.append({"id": eid, "node": nid, "summary": summary, "content": content, "ref": ref, "kind": kind})
        self._save(actor, "evidence")
        return eid, dup is None

    def subtree_ids(self, nid):
        out = [nid]
        for i in out:
            out += [n["id"] for n in self.data["nodes"] if n["parent"] == i]
        return out

    def evidence(self, node_id=None):
        """beacon's columns; the excerpt is a clip of the content."""
        return [{"id": e["id"], "node_id": e["node"], "kind": e["kind"], "summary": e["summary"], "ref": e["ref"],
                 "excerpt": e["content"] or ""} for e in self.data.get("evidence", ()) if node_id in (None, e["node"])]

    @_tx
    def set_status(self, nid, status, reason="", assumption="", evidence_ids=(), actor="worker"):
        if status == "dead_end" and not assumption:
            raise LedgerError("dead_end needs the assumption it rests on")
        self._node(nid)["status"] = status
        self._save(actor, "status")
        return {"id": nid, "to": status}

    def propose_done(self, pid, candidate, evidence_ids, summary="", actor="worker"):
        """Real beacon's order: the candidate is recorded pending_verification first, then the verify command runs
        (FAKE_PROPOSE_SLEEP: a real child `/bin/sh -c 'sleep N'`, as beacon's shellrun starts it, in the helper's
        process group; FAKE_CHILD_PIDFILE gets its pid), then the verifier settles it."""
        self._record_pending(pid, candidate, evidence_ids, actor)    # its own transaction, as in beacon
        if os.environ.get("FAKE_PROPOSE_SLEEP"):
            secs = f"{float(os.environ['FAKE_PROPOSE_SLEEP']):g}"
            pidfile = os.environ.get("FAKE_CHILD_PIDFILE")
            # the shell (pid written here) and its own child `sleep` (pid written by the shell): both must die
            script = 'sleep "$1" & echo $! >> "$2"; wait' if pidfile else 'sleep "$1"; :'
            child = subprocess.Popen(["/bin/sh", "-c", script, "sh", secs, pidfile or ""])
            if pidfile:
                with open(pidfile, "a") as fh:
                    fh.write(f"{child.pid}\n")
            child.wait()
        cmd = self.problem(pid).get("verify_cmd")
        if os.environ.get("FAKE_VERIFY") == "run" and cmd:      # the check itself, as beacon runs it; red: the problem is open again
            got = subprocess.run(["/bin/sh", "-c", cmd], cwd=self.workdir(), capture_output=True, text=True)
            return self._settle(pid, not got.returncode, actor, (got.stdout + got.stderr).strip() or f"exit {got.returncode}", red=True)
        return self._settle(pid, os.environ.get("FAKE_VERIFY") == "pass", actor)     # the verdict: another one

    @_tx
    def _record_pending(self, pid, candidate, evidence_ids, actor):
        if not evidence_ids:
            raise LedgerError("propose_done needs evidence ids")
        p = self.problem(pid)
        if p["status"] in ("done", "abandoned"):
            raise LedgerError(f"{pid} is already {p['status']}")
        p["candidate"] = candidate
        p["status"] = "pending_verification"
        self._save(actor, "propose_done")

    @_tx
    def _settle(self, pid, ok, actor, detail=None, red=False):
        p = self.problem(pid)
        p["status"] = "done" if ok else "in_progress" if red else "pending_verification"
        self._save(actor, "propose_done")
        return {"status": p["status"], "verified": True if ok else False if red else None,
                "detail": detail if detail is not None else "fake verify" if ok else ""}

    def workdir(self):
        """beacon's: the ledger meta `workdir` (init's --workdir), else the run's own directory."""
        return self.data.get("workdir") or self.run

    def config(self):
        return dict({"problem_approval": "auto"}, **(self.data.get("config") or {}))

    def _meta_get(self, key, default=None):
        """beacon's: the stored meta value (for "config": only what was set, without the defaults)."""
        return self.data.get(key, default)

    @_tx
    def set_config(self, key, value, actor="human"):
        """Like beacon's: only known keys, problem_approval checked; stored in the run's config."""
        if key not in CONFIG_KEYS:
            raise LedgerError(f"unknown config key {key!r}")
        if key == "problem_approval" and value not in ("auto", "human"):
            raise LedgerError("problem_approval must be one of ('auto', 'human')")
        self.data.setdefault("config", {})[key] = value
        self._save(actor, "config")
        return {"key": key, "value": value}

    @_tx
    def propose_problem(self, title, rationale="", evidence_ids=(), actor="worker"):
        """Like beacon's: todo at once under problem_approval=auto, "proposed" (waiting) under human."""
        title, rationale = (title or "").strip(), (rationale or "").strip()
        if len(title) < 8 or len(rationale) < MIN_REASON:
            raise LedgerError("a proposed problem needs a title and a rationale")
        if any(_norm_title(p["title"]) == _norm_title(title) for p in self.data["problems"]):
            raise LedgerError("already that problem")
        status = "todo" if self.config().get("problem_approval") == "auto" else "proposed"
        pid = f"P{len(self.data['problems']) + 1}"
        self.data["problems"].append({"id": pid, "title": title, "status": status, "candidate": None,
                                      "verify_cmd": None, "rationale": rationale, "source": actor})
        self._save(actor, "propose_problem")
        return {"id": pid, "title": title, "status": status, "evidence": list(evidence_ids or [])}

    @_tx
    def accept_problem(self, problem_id, accept=True, note="", actor="human"):
        if actor not in HUMAN_ACTORS:
            raise LedgerError("only the human accepts or rejects a proposed problem")
        p = self.problem(problem_id)
        if p["status"] != "proposed":
            raise LedgerError(f"{problem_id} is not a proposed problem (problem, {p['status']})")
        if not accept and len((note or "").strip()) < MIN_REASON:
            raise LedgerError("say why it is rejected")
        p.update(status="todo" if accept else "abandoned", reason=note or ("accepted by the human" if accept else ""))
        self._save(actor, "accept_problem" if accept else "reject_problem")
        return {"id": problem_id, "accepted": accept, "note": note}

    @_tx
    def set_verify_cmd(self, problem_id, cmd, actor="human"):
        """Like beacon's: human actors only, a problem, a non-empty command, not on a done / abandoned problem.
        FAKE_SET_VERIFY_REFUSE: refuse (a LedgerError); FAKE_SET_VERIFY_EXIT: the helper process dies here."""
        if actor not in HUMAN_ACTORS:
            raise LedgerError("only the human can change a verify command")
        if os.environ.get("FAKE_SET_VERIFY_EXIT"):
            os._exit(3)
        if os.environ.get("FAKE_SET_VERIFY_REFUSE"):
            raise LedgerError(os.environ["FAKE_SET_VERIFY_REFUSE"])
        p = self.problem(problem_id)
        cmd = (cmd or "").strip()
        if not cmd:
            raise LedgerError("the new verify command is empty")
        if p["status"] in ("done", "abandoned"):
            raise LedgerError(f"{problem_id} is {p['status']}; reopen it first")
        had = bool(p.get("verify_cmd"))
        p["verify_cmd"] = cmd
        self._save(actor, "set_verify")
        return {"id": problem_id, "had_command": had}

    def close(self):
        pass
