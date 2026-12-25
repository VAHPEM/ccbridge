# -*- coding: utf-8 -*-
"""A finish commit's message and trailers (orch_finish re-exports them): trailer dedupe, appending to a trailer
block, the default message from the ledger's problems, and `tilde`: no message names the home folder."""
import os
import re

from . import stream

TRAILER_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]*)[ \t]*:(.*)$")


def tilde(text):
    """`text` with the home folder's path (as named and resolved) written `~`: the repositories are public. A longer
    name (`<home>2`) and another path that only holds it (`/mnt<home>`) stay; `-I<home>` and `file://<home>` do not."""
    home = os.path.expanduser("~")
    homes = {h.rstrip("/") for h in (home, os.path.realpath(home))} - {""}
    if not text or not homes:
        return text
    found = "|".join(re.escape(h) for h in sorted(homes, key=len, reverse=True))

    def sub(m):
        pre = m.group(1)
        other = re.search(r"\w", pre) and not re.fullmatch(r"-[A-Za-z]+", pre)
        return m.group(0) if other else pre + "~"
    return re.sub(r"""([^\s'"`=:,;@()\[\]{}<>|]*)(?:%s)(?![\w-]|\.[\w-])""" % found, sub, text)


def _trailer_key(line):
    """A line's identity as a trailer: key case-insensitive, `Key:value` = `key :  value`; other lines by
    their words."""
    m = TRAILER_RE.match(line.strip())
    if m:
        return m.group(1).casefold() + ": " + " ".join(m.group(2).split()).casefold()
    return " ".join(line.split()).casefold()


def dedupe_trailers(trailers, message=""):
    """The trailers not already in `message` (as a whole line, ignoring case and spacing), each once."""
    seen = {_trailer_key(ln) for ln in (message or "").splitlines() if ln.strip()}
    out = []
    for tr in trailers:
        k = _trailer_key(tr)
        if k and k not in seen:
            seen.add(k)
            out.append(tr.strip())
    return out


def _ends_in_trailer_block(message):
    """True when the message's last paragraph (not its subject) is a trailer block: every line `Key: value`
    or an indented continuation, the first one a `Key: value`."""
    paras = [p for p in re.split(r"\n[ \t]*\n", message.strip("\n")) if p.strip()]
    if len(paras) < 2:
        return False
    lines = paras[-1].splitlines()
    return bool(TRAILER_RE.match(lines[0])) and all(TRAILER_RE.match(ln) or ln[:1] in (" ", "\t") for ln in lines)


def with_trailers(message, trailers):
    """`message` plus the trailers it does not already hold; appended to its trailer block when it ends in one
    (a blank line before them would orphan that block), else as a new paragraph."""
    extra = dedupe_trailers(trailers, message)
    if not extra:
        return message
    body = message.rstrip()
    sep = "\n" if _ends_in_trailer_block(body) else "\n\n"
    return body + sep + "\n".join(extra) + "\n"


def _default_message(t, s, trailers):
    lines = [tilde(t.data["title"])[:72], ""]      # shortened before any cut: a cut path would keep the name
    for p in (s or {}).get("problems", []):
        cand = stream.one_line(tilde(p.get("candidate") or ""), 160)
        lines.append(f"- {p['id']} {stream.one_line(tilde(p['title']), 90)}: {p['status']}" + (f" ({cand})" if cand else ""))
    lines += ["", f"ccbridge task {t.id}; beacon run {tilde(str(t.data.get('beacon_run')))}."]
    if trailers:
        lines += [""] + list(trailers)
    return "\n".join(lines) + "\n"
