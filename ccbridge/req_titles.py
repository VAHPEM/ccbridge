# -*- coding: utf-8 -*-
"""Short REQ titles (at most 60 characters): `derive_title` (old REQs, no model), `req_title`, `req_label`; the
checks of `req new --title` / `rename REQ-<n>`, the follow-up title, and `backfill` (writes `title` where missing).
The contract with the pane names (Eureka plan, T1 / T2): exactly derive_title, req_title, req_label."""
import os
import re

MAX = 60
_STOPS = (". ", "? ", "! ", ";", " (", "\n")
_MIN_CLAUSE = 12


def _cut(text: str) -> str:
    """`text` (whitespace collapsed) cut at a word boundary to at most MAX characters, "…" when cut."""
    text = " ".join((text or "").split())
    if len(text) <= MAX:
        return text
    head = text[:MAX - 1]
    if text[MAX - 1] != " " and " " in head:      # inside a word: back to the last space
        head = head[:head.rindex(" ")]
    head = head.rstrip(" ,;:.-")
    return (head or text[:MAX - 1]) + "…"


def derive_title(question: str) -> str:
    q = (question or "").strip()
    first = q
    for stop in _STOPS:
        i = q.find(stop)
        while i != -1 and len(" ".join(q[:i].split())) < _MIN_CLAUSE:    # too short: look for the next one
            i = q.find(stop, i + 1)
        if i != -1 and i < len(first):
            first = q[:i]
    first = " ".join(first.split()).rstrip(".?!;:, ")
    return _cut(first) or "untitled"


def req_title(req: dict) -> str:
    t, q = req.get("title"), req.get("question")
    t = t if isinstance(t, str) and t.strip() else derive_title(q if isinstance(q, str) else "")
    return " ".join(t.split()).encode("utf-8", "replace").decode("utf-8")      # lone surrogates: UTF-8 safe


def req_label(req: dict) -> str:
    return f"{req.get('id')}: {req_title(req)}"


def check_title(title) -> str:
    """The title of `req new --title` / `rename`: 1-60 characters after strip, else OrchestratorError."""
    from .orch_base import OrchestratorError
    t = " ".join(title.split()) if isinstance(title, str) else ""
    if not t or len(t) > MAX:
        raise OrchestratorError(f"refused: a REQ title is 1-{MAX} characters (--title \"<text>\"); got "
                                f"{len(t)} characters")
    return t


def new_title(title, prev=None) -> str:
    """`req_new`'s title: checked when given (or when no REQ is followed), else the follow-up's automatic one."""
    from . import eureka_store as store
    return check_title(title) if title is not None or not prev else follow_up_title(store.read_req(prev))


def follow_up_title(prev: dict) -> str:
    """The automatic title of a follow-up of REQ `prev`: "Follow-up of REQ-42: <its title>" within MAX."""
    head = f"Follow-up of {prev.get('id')}: "
    return head + _cut_to(req_title(prev), MAX - len(head))


def _cut_to(text, room):
    if len(text) <= room:
        return text
    head = text[:max(room - 1, 1)]
    if text[len(head)] != " " and " " in head:
        head = head[:head.rindex(" ")]
    return head.rstrip(" ,;:.-") + "…"


def _fill(d):
    if not (isinstance(d.get("title"), str) and d["title"].strip()):
        d["title"] = derive_title(d.get("question") or "")


def backfill(dry_run=False) -> list:
    """Write `title` into every REQ that lacks one (all repos). -> the ids written (dry run: would be). A second
    run finds none."""
    from . import eureka_store as store
    out = []
    for r in store.all_reqs(dirs_only=True):
        t = r.get("title")
        if isinstance(t, str) and t.strip():
            continue
        out.append(r["id"])
        if not dry_run:
            store.update_req(r["id"], _fill)
    return out


def find_req(ref):
    """`REQ-<n>` or `<repo>:REQ-<n>` -> the REQ id, else None (not a REQ ref). LookupError when the REQ is missing
    or lives in another repo than `<repo>`."""
    m = re.fullmatch(r"(?:([^:\s]+):)?(?i:req)-([1-9][0-9]*)", (ref or "").strip())
    if not m:
        if re.fullmatch(r"(?:[^:\s]+:)?req-\d+", (ref or "").strip(), re.IGNORECASE):
            raise LookupError(f"{ref}: not a REQ id (REQ-<n>, n from 1)")
        return None
    from . import eureka_store as store
    rid = store.resolve_req(m.group(2))
    if m.group(1):
        from . import repoid_now
        r = store.read_req(rid)
        repo = repoid_now.name(r)
        if m.group(1) not in (repo, os.path.basename(repoid_now.of(r)), os.path.basename((r.get("repo") or "").rstrip("/"))):
            raise LookupError(f"{rid} is a REQ of {repo}, not of {m.group(1)}")
    return rid
