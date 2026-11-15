"""Fake beacon.ledger for ccbridge's tests: a JSON file at <run>/ledger.db with the same calls the
orchestrator helper makes. Mirrors the actor rule of the real ledger (HUMAN_ACTORS)."""
import json
import os

HUMAN_ACTORS = ("human", "orchestrator")


class LedgerError(Exception):
    pass


def load(run):
    with open(os.path.join(run, "ledger.db")) as fh:
        return json.load(fh)


def save(run, data):
    with open(os.path.join(run, "ledger.db"), "w") as fh:
        json.dump(data, fh)


def create(run, titles):
    os.makedirs(run, exist_ok=True)
    save(run, {"problems": [{"id": f"P{i}", "title": t, "status": "todo", "candidate": None, "verify_cmd": None}
                            for i, t in enumerate(titles, 1)], "questions": [], "events": [], "nodes": []})


class Ledger:
    def __init__(self, run):
        self.run = run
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

    def verify(self, pid, accept, note="", actor="human"):
        self._human(actor)
        p = self.problem(pid)
        if p["status"] != "pending_verification":
            raise LedgerError(f"{pid} is {p['status']}, not pending_verification")
        p["status"] = "done" if accept else "in_progress"
        self._save(actor, "verify")
        return {}

    def pick(self, node, actor="human"):
        self._human(actor)
        self._save(actor, "pick")
        return {"id": node}

    def reopen(self, node, note="", actor="human"):
        self._human(actor)
        p = self.problem(node)
        p["status"] = "in_progress"
        self._save(actor, "reopen")
        return {}

    def add_node(self, parent, title, rationale="", kind=None, actor="worker"):
        nid = f"{parent}.S{len(self.data['nodes']) + 1}"
        self.data["nodes"].append({"id": nid, "parent": parent, "title": title, "source": actor})
        self._save(actor, "add_node")
        return nid

    def close(self):
        pass
