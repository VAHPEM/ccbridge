# -*- coding: utf-8 -*-
"""Ve's questions on the board (docs/ARCHITECTURE.md "Questions during a run"): the one list every page and count reads, and the answer.

`Asks(person)`    the open questions of the queue (`askq`), the oldest first. A task's `needs_ve` that the queue also holds is no second
                  question (`named`).
`term_key`        the Terminal's key of the repository a question is about: data of its own (`term_key`), never read out of a text.
`goes_on`         is this task (or step) something of its plan that goes on while a question waits?
`POST /api/term/ask` {"id", "choice": [labels], "words"} -> 200 {"id", "state"}; 409 {"error", "state"}: withdrawn, answered before or not
                  valid, and nothing was written. Answered by the board alone (`boardforward`), never by the terminal server.

Only Ve can send: the request needs a login (401), no foreign `Origin` and a JSON body (a foreign page cannot send one unasked), and
the process at the other end of the socket must have no pane host, job, REQ background run or Claude Code above it (`refusal`: 403, also
when that cannot be told). Known limit: one account; a process that leaves its ancestors behind is not told from Ve's.
Standard library only."""
import json
import os
import re
import unicodedata
from urllib.parse import urlsplit

from . import askq, askq_file, boardsock, boardvouch, config, corehome, orch_base, orch_ident, procenv, proctree, repoid, webparts
from .orch_base import OrchestratorError

PATH = "/api/term/ask"
BODY_MAX = 64 * 1024                       # `askq.WORDS_MAX` characters of any script, and the choice
OWN_ORIGIN = "ccbridge://board"            # the window's page (`deskapp_scheme`), should it ever say so
WAITS = ("queued", "needs_orchestrator", "lost", "failed_to_start")     # a run's status: it waits for a slot or its orchestrator
_ENV = tuple(f"{v}=".encode() for v in (*orch_ident._WORKER_VARS, orch_base.REQBG_VAR))
_HOST = re.compile(r"\s-m ccbridge\.ptyhost(?:\s|$)")
_CLAUDE = re.compile(r"^(?:\S*/)?claude(?:\s|$)|^\S*/claude/versions/|^(?:\S*/)?(?:node|bun)\s+(?:-\S+\s+)*\S*/(?:claude|claude-code/\S+)(?:\s|$)")
# what draws nothing, a box, or other text in another order (controls, U+202A-202E, U+2066-2069, zero-width ones, fillers, halves of a pair,
# private ones), and the "<" of a text that looks like a mark; the joiner and U+FE0F stay where an emoji needs them (group 1: the rest)
_EMOJI = ("\xa9\xae\u203c\u2049\u2122\u2139\u2194-\u2199\u21a9\u21aa\u231a\u231b\u2328\u23cf\u23e9-\u23f3\u23f8-\u23fa\u24c2\u25aa\u25ab\u25b6\u25c0\u25fb-\u25fe"
          "\u2600-\u27bf\u2934\u2935\u2b05-\u2b07\u2b1b\u2b1c\u2b50\u2b55\u3030\u303d\u3297\u3299\U0001f000-\U0001faff")
_UNSEEN = re.compile(f"(?<=[{_EMOJI}\ufe0f])\u200d(?=[{_EMOJI}])|(?<=[{_EMOJI}])\ufe0f|(?<=[0-9#*])\ufe0f(?=\u20e3)|("
                     "[\0-\x08\x0b-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e\u2060-\u206f\u2800\u3164"
                     "\ud800-\uf8ff\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d159\U0001d173-\U0001d17a\U000e0000-\U0010ffff]|<(?=U\\+))")
_SPELLED = re.compile("([^ -~]|<(?=U\\+))")
_REC = re.compile(r"\s*\(recommended\)$", re.I)
UNKNOWN = "it cannot be told which process sends this; only Ve answers a question"


# --- the list -------------------------------------------------------------------------------------------------------
def shown(text, unseen=_UNSEEN):
    """`text` as Ve may see it: a character that is not seen itself is named (`<U+200B>`), so two texts that differ by one look different."""
    return unseen.sub(lambda m: f"<U+{ord(m[1]):04X}>" if m[1] else m[0], str(text or "").replace("\r\n", "\n"))


def _names(labels):
    """What the buttons of one question say (`recommended` is drawn beside it). Labels that would still look the same (an emoji's joiner,
    a letter in one piece or in two, how "(Recommended)" is written) are spelled out: whole, each character beyond ASCII named."""
    names = [_REC.sub("", shown(x)) for x in labels]
    looks = [(unicodedata.normalize("NFC", re.sub("[\u200d\ufe0f]", "", n)), bool(_REC.search(x))) for n, x in zip(names, labels)]
    return [shown(x, _SPELLED) if looks.count(k) > 1 else n for n, k, x in zip(names, looks, labels)]


def _whole(e, qid):
    """Has the queue's object `e` the shape every reader here relies on? One that is over is read by none."""
    if e.get("state") in (askq_file.TAKEN, askq_file.WITHDRAWN):
        return True
    opts, ts = e.get("options") or [], e.get("asked_ts")
    return (e.get("state") in (askq_file.OPEN, askq_file.ANSWERED) and e.get("id") == qid and isinstance(e.get("text"), str) and bool(e["text"].strip())
            and all(isinstance(e.get(k) or "", str) for k in ("header", "parks", "plan", "task", "repo", "asked_by", "asked_at"))
            and (ts is None or type(ts) in (int, float) and 0 <= ts < 1e11) and isinstance(opts, list)      # NaN is in no range
            and all(isinstance(o, dict) and isinstance(o.get("label"), str) and o["label"].strip() and isinstance(o.get("description") or "", str) for o in opts))


def _copies(person):
    """The core cannot look into a home: the copies of `person`'s queue in the store (`askq_mark._mirror`). One that is no whole entry is left out."""
    from . import store_kv
    got = [(k.rpartition("/")[2], e) for k, e in store_kv.under(f"{person}/askq/").items()]
    got = [e for qid, e in got if isinstance(e, dict) and askq_file.QID.fullmatch(qid) and _whole(e, qid)]
    return [dict(e, person=askq.person_of(e)) for e in sorted(got, key=lambda e: int(e["id"][1:]))]


def _entries(person):
    """`askq.every()`; one that cannot be read, or is no whole entry, is there as a question that says so, and hides no other."""
    if corehome.is_core():
        return _copies(person)
    home, out = config.home(), []
    for qid in askq_file.ids(home):
        try:
            e = askq_file.read(askq_file.path_of(home, qid))
            if e is not None and not _whole(e, qid):
                raise ValueError("no whole entry")
            if e is not None and e["state"] == askq_file.OPEN:
                json.dumps(e, ensure_ascii=False).encode("utf-8")      # as the page gets it: half of a surrogate pair cannot be sent
                e = dict(e, person=askq.person_of(e))
        except (OSError, ValueError, RecursionError):
            e = {"id": qid, "state": askq_file.OPEN, "broken": True, "text": f"Question {qid} cannot be read: its file in the queue is damaged."}
        if e is not None:
            out.append(e)
    return out


def _row(e):
    """`label` is the queue's own, which an answer names; everything else that a page draws is `shown`."""
    opts = e.get("options") or []
    return {"id": e["id"], "text": shown(e.get("text")), "header": shown(e.get("header")), "multi": e.get("multi") is True,
            "options": [{"label": o["label"], "shown": name, "description": shown(o.get("description")),
                         "recommended": o["label"].lower().endswith(askq_file.RECOMMENDED)} for o, name in zip(opts, _names([o["label"] for o in opts]))],
            "parks": shown(e.get("parks")), "plan": e.get("plan") or "", "task": e.get("task") or "", "repo": e.get("repo") or "",
            "since": e.get("asked_ts") or webparts.parse_ts(e.get("asked_at")), "broken": bool(e.get("broken"))}


def question(d):
    """(question, since) of a task's mark `needs_ve` that Ve has not answered (answered and not taken is the pane's turn: `askq_wait`), else None."""
    ve = d.get("needs_ve") if isinstance(d, dict) else None
    q = ve.get("question") if isinstance(ve, dict) and not ve.get("answered") else None
    q = " ".join(shown(q).split()) if isinstance(q, str) else ""
    return (q, webparts.parse_ts(ve.get("since"))) if q else None


def moves(run, tid, at):
    """Does the task go on by itself, whatever Ve is asked about it? `at`: a page's facts (`batch`, `queue`, `reviews`)."""
    return run["status"] in ("running", "queued") or tid in at.batch or tid in at.queue or any(r["status"] == "running" for r in at.reviews.get(tid, ()))


class Asks:
    def __init__(self, person):
        live = [e for e in _entries(person) if e.get("state") in (askq_file.OPEN, askq_file.ANSWERED)]
        self.named = {e["task"] for e in live if e.get("task")}      # the queue speaks for these tasks, also for one answered and not taken
        self.rows = [_row(e) for e in live if e["state"] == askq_file.OPEN and (e.get("broken") or e["person"] == person)]

    def of_task(self, tid):
        return [q for q in self.rows if tid and q["task"] == tid]

    def asked(self, run, tid, d):
        """(question, since) about the task `tid` (its `run`, its task.json `d`): the queue's oldest, else what `task ask-ve` left; None."""
        for q in self.of_task(tid):
            return " ".join(q["text"].split()), q["since"]
        return question(d) if run["open"] and tid not in self.named else None

    def of_plan(self, tid, tasks=()):
        return [q for q in self.rows if tid and q["plan"] == tid or q["task"] and q["task"] in tasks]

    @staticmethod
    def about(q, of_task):
        """The run (of runs.json) a question is about: its task's, else its plan's, None."""
        return of_task.get(q["task"]) or of_task.get(q["plan"])

    @staticmethod
    def repo(q, run):
        """The folder a question is about: its run's, else the one it was asked in."""
        return run["repo"] if run else q["repo"]

    def place(self, needs, runs, repos):
        """Give Ve's questions in runs.json's `needs` their `term_key`."""
        of, mine = {r["id"]: r for r in runs}, {q["id"]: q for q in self.rows}
        for n in needs:
            if n["who"] == "ve":
                n["term_key"] = term_key(self.repo(mine.get(n.get("ask"), {"repo": ""}), of.get(n["run"])), repos)

    @staticmethod
    def project(q, run):
        return run["project"] if run else repoid.label(q["repo"]) if q["repo"] else ""

    def into(self, needs, of_task):
        """runs.json's `needs` with the queue's questions in front, and without a task's mark that the queue holds itself."""
        marked = {of_task[tid]["id"] for tid in self.named if tid in of_task}
        out = []
        for q in self.rows:
            run, text = self.about(q, of_task), " ".join(q["text"].split())
            out.append({"run": run and run["id"], "project": self.project(q, run), "kind": "decision", "node": None,
                        "text": text if len(text) <= 300 else text[:299] + "…", "who": "ve", "ask": q["id"], "since": q["since"] and round(q["since"])})
        return out + [n for n in needs if n["who"] != "ve" or n["run"] not in marked]


def term_key(path, repos):
    """The Terminal's key of the repository in the folder `path`, among `repos` (runs.json's rows); None: unknown, or the Terminal does not list it."""
    if not path:
        return None
    keys = {x["repo"]: x["term_key"] for x in repos if x.get("term_key")}
    if path in keys:
        return keys[path]
    k = repoid.key(path)                                               # another way to write the folder, or one that was moved
    return k if k in keys.values() else None


def goes_on(state, status):
    """`state`: a task's or step's on the pages; `status`: its run's, None for a step that nobody started."""
    return state in ("working", "review", "merging", "merge") or state == "waiting" and (status is None or status in WAITS)


# --- who sends ------------------------------------------------------------------------------------------------------
def refusal(pid):
    """Why the process `pid` may not act for Ve, None: it may. Looked at: itself, all above it, and what leads their sessions and groups
    (a child that was left behind keeps those) with its parent."""
    plain = proctree._ps(proctree.PS_NOENV)
    if not plain or pid <= 1:                                          # 0: a process of another pid namespace, as a job's box is
        return UNKNOWN
    chain, p = [], pid
    while p > 1:
        if p not in plain or p in chain:
            return UNKNOWN
        chain.append(p)
        p = plain[p][0]
    if p != 1:
        return UNKNOWN                                                 # the chain ends outside what this process can see
    look = set(chain)
    for p in chain:
        leaders = {plain[p][1]}
        try:
            leaders.add(os.getsid(p))
        except OSError:
            return UNKNOWN                                             # it ended while we looked
        for x in leaders & set(plain):
            look |= {x, plain[x][0]} & set(plain)
    look.discard(1)
    for p in sorted(look):
        text = plain[p][3]
        what = ("a pane" if _HOST.search(text) else "a job" if orch_base._is_runner(text) else "a background run" if orch_base._is_reqbg(text)
                else "Claude Code" if _CLAUDE.search(text) else None)
        if what:
            return f"this comes from a process under {what}; only Ve answers a question"
    # the user's systemd starts the app; what it was told at some time says nothing about who asks
    envs = procenv.environs([p for p in look if not procenv.USER_MANAGER.match(plain[p][3])])
    if procenv.over(pid) or any(env is None for env in envs.values()):
        return UNKNOWN
    # a hidden one cannot be told; but sshd hides itself, and what another account's process (root's sshd) started is a login, not a worker
    if any(not env and procenv.hidden(p) and (plain[p][0] <= 1 or procenv.ours(plain[p][0]) is not False) for p, env in envs.items()):
        return UNKNOWN
    if any(x.startswith(v) and len(x) > len(v) for env in envs.values() for x in env for v in _ENV):
        return "this comes from a worker's or a pane's process; only Ve answers a question"
    return None


# --- the answer -----------------------------------------------------------------------------------------------------
def _said(qid, err, person):
    """(why the question `qid` takes no answer, its state): in the page's words when it is not open any more, else `err`'s own. With an account for
    each person a number is looked up in `person`'s own queue alone, and one that is not there is not theirs."""
    try:
        q = askq.get(qid)
    except (OrchestratorError, OSError, ValueError):
        own = corehome.is_person() and "there is no question" in str(err)
        return f"{err} of {person}'s: a question of another person is theirs alone to answer" if own else str(err), None
    if q["state"] == askq_file.WITHDRAWN:
        return f"{q['id']} was withdrawn" + (f": {q['why']}" if q.get("why") else "") + ". Nothing was sent.", q["state"]
    if q["state"] != askq_file.OPEN:
        return f"{q['id']} was already answered. Nothing was sent.", q["state"]
    return str(err), q["state"]


def _json(h):
    """-> the request's JSON object, or (status, why)."""
    if (h.headers.get("Content-Type") or "").partition(";")[0].strip().lower() != "application/json":
        return 400, "a JSON body required"
    try:
        n = int(h.headers.get("Content-Length") or "")
    except ValueError:
        return 400, "Content-Length required"
    if not 0 <= n <= BODY_MAX:
        return (413, "The answer is too long.") if n > 0 else (400, "bad Content-Length")
    try:
        doc = json.loads(h.rfile.read(n).decode("utf-8"))
    except (ValueError, RecursionError):
        return 400, "body is not JSON"
    return doc if isinstance(doc, dict) else (400, "body is not an object")


def _body(h):
    """-> an answer's JSON object, or (status, why)."""
    doc = _json(h)
    if isinstance(doc, tuple):
        return doc
    ok = isinstance(doc.get("id"), str) and isinstance(doc.get("words", ""), str) and isinstance(
        doc.get("choice", []), list) and all(isinstance(c, str) for c in doc.get("choice", []))
    return doc if ok else (400, "id (string), choice (list of strings) and words (string) required")


def _own_page(h):
    origin, site = h.headers.get("Origin"), h.headers.get("Sec-Fetch-Site")
    if origin is not None:
        o = urlsplit(origin)
        if f"{o.scheme}://{o.netloc}" != OWN_ORIGIN:
            return False
    return site in (None, "same-origin", "none")


def route(h, method, person, head=False):
    """Answer `person`'s request to PATH on the board -> True."""
    from . import webterm
    h.close_connection = True

    def say(status, doc):
        webterm.send_json(h, status, doc, head, store=True)
        return True
    if method != "POST":
        return say(405, {"error": "method not allowed"})
    if not _own_page(h):
        return say(403, {"error": "refused: this request comes from another page"})
    login = h.headers.get(boardsock.LOGIN)
    try:
        bad = boardvouch.refused(person, login, boardsock.peer(h.connection)[0])
    except OSError:
        bad = 403, f"refused: {UNKNOWN}"
    if bad:
        return say(bad[0], {"error": bad[1]})
    doc = _body(h)
    if isinstance(doc, tuple):
        return say(doc[0], {"error": doc[1]})
    return say(*(boardvouch.answer(person, login, doc) if corehome.is_core() else take(person, doc)))


def take(person, doc):
    """Write the answer into the queue of this home. -> (status, JSON)"""
    try:
        e = askq.board_answer(doc["id"], doc.get("choice", []), doc.get("words", ""), person)
    except OrchestratorError as err:
        text, state = _said(doc["id"], err, person)
        return 409, {"error": text, "state": state}
    except (OSError, ValueError) as err:
        return 500, {"error": f"the answer was not written: {type(err).__name__}"}
    return 200, {"id": e["id"], "state": e["state"]}
