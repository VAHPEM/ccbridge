# -*- coding: utf-8 -*-
"""Which part of a turn's last message only names questions that wait in Ve's queue (docs/ARCHITECTURE.md "Questions during a
run"). `termhook` loads this file by its path (`-I`): standard library only, nothing of ccbridge.

A sentence that names a waiting id is passed over only when no word is left after the ids, the few phrases below and the
stored words of those questions are taken away (`only_names`). Any other word keeps it, so an unknown word never loses a
question: a turn that is sent back once costs less than one nobody hears of. Never add a word that can ask or name new
work ("should", "may", "approve", a bare "open")."""
import re

SENTENCE = re.compile(r"(?<=[.!?？])\s+")
# every marker `termask.ITEM` knows, and "ii."
ITEM = re.compile(r"^\s*(?:(?:[-*+•–]|\(?\w{1,2}[.)]|[*_]+\(?(?:\d{1,2}|[a-h])[.)][*_]*)\s|\d\ufe0f?\u20e3)")
BLOCK = re.compile(r"^\s*(?:[|>]|```|~~~)")          # a table, a quote, a code block: the hook takes it for open things
NUMBERED = re.compile(r"(?<!\w)\(?\d{1,2}[.)]\s")
NAMES = re.compile(r"\bQ[1-9]\d{0,8}\b")
MARKUP = re.compile(r"[*_`\x00]")
AND = r"(?:and|also|plus|as\s+well\s+as|và|cũng)"
_ID = r"(?=\s*\x00)"                             # \x00 stands for a waiting id
_REPLY = r"(?:answers?|decisions?|reply|replies)"
_FOR = r"(?:\s+for\s+(?:you|ve)(?:\s+to\s+(?:answer|decide))?|\s+(?:for|on)\s+your\s+" + _REPLY + r")?"
PHRASES = re.compile(r"(?<!\w)(?:" + "|".join((
    # in front of an id: "your answers to Q1", "please answer question Q1"
    r"(?:please\s+)?(?:give\s+)?(?:your\s+)?" + _REPLY + r"(?:\s+and\s+" + _REPLY + r")?\s+(?:to|on|for|about)"
    r"(?:\s+the)?(?:\s+questions?)?" + _ID,
    r"(?:please\s+)?(?:answer|decide(?:\s+on)?|(?:the\s+)?questions?)(?:\s+questions?)?" + _ID,
    r"(?:bạn\s+)?(?:câu\s+)?trả\s+lời(?:\s+cho)?(?:\s+câu(?:\s+hỏi)?)?" + _ID, r"câu(?:\s+hỏi)?" + _ID,
    # the state of a question: "Q1 is still open", "Q1 and Q2 are waiting for you"
    r"(?:(?:is|are|still|both)\s+){1,3}(?:open|in\s+(?:the|your)\s+queue)" + _FOR, r"in\s+(?:the|your)\s+queue",
    r"(?:(?:is|are|still|both)\s+){0,3}(?:queued|parked|pending|unanswered|waiting|waits?)" + _FOR,
    r"(?:(?:i|we)\s+)?(?:still\s+)?needs?\s+your\s+" + _REPLY,
    r"(?:(?:vẫn|còn|đang)\s+){1,3}(?:mở|chờ|đợi)(?:\s+(?:bạn|ve)(?:\s+trả\s+lời)?)?", r"(?:đang\s+)?trong\s+hàng\s+đợi",
    # what goes on without the answer
    r"(?:(?:i|we)\s+(?:will\s+)?(?:go\s+on|continue)\s+with|going\s+on\s+with)\s+the\s+rest", r"the\s+rest\s+goes\s+on",
    AND, r"or", r"hay", r"hoặc")) + r")(?!\w)", re.I)
BRACKET = re.compile(r"^\s*\((?!\s*" + AND + r"(?!\w))([^()?？]*)\)", re.I)       # directly behind an id, asking nothing
NOUN = re.compile(r"(?<!\w)(?:the|an?)\s+(\w+)", re.I)
NAMED = re.compile(r"(?<!\w)(?:the|an?)\s+(\w+)\s+\((Q[1-9]\d{0,8})\)", re.I)           # "the port (Q1)"
AFTER_AND = re.compile(r"(?:(?<!\w)" + AND + r"|[&+])[\s:,]*$", re.I)


def _texts(e):
    """The question of entry `e`, its sentences, its header and its options' labels, without the mark at their end."""
    text = str(e.get("text") or "")
    labels = [o.get("label") for o in e.get("options") or () if isinstance(o, dict)]
    more = [re.sub(r"\s*\([^()]*\)$", "", str(t or "").strip()) for t in [e.get("header")] + labels]
    return [t for t in (t.strip().rstrip(".!?？:") for t in [text] + re.split(r"(?<=[.!?？])\s+", text) + more) if t]


def _own(s, texts):
    """`s`, which stands behind an id, without that question's own words (`texts`, as stored): a whole text of it ("which
    port should it use", an option) or "the <word of it>". In brackets that name one such noun, others beside it are its
    description too ("the port, and the host"). What begins with an "and" is no text of it."""
    known = _words(texts)

    def described(m):
        nouns = [n.lower() in known for n in NOUN.findall(m.group(1))]
        return "(" + NOUN.sub("|", m.group(1)) + ")" if any(nouns) else m.group()
    s = BRACKET.sub(described, s)
    for words in sorted((MARKUP.sub("", t).split() for t in texts), key=len, reverse=True):
        if words:
            s = re.sub(r"(?<!\w)(?:(?:the|an?)\s+)?" + r"\s+".join(map(re.escape, words)) + r"(?!\w)",
                       lambda m: m.group() if AFTER_AND.search(m.string[:m.start()]) else "|", s, flags=re.I)
    return NOUN.sub(lambda m: "|" if m.group(1).lower() in known else m.group(), s)


def _words(texts):
    return {w for t in texts for w in re.findall(r"\w+", MARKUP.sub("", t).lower())}


def only_names(s, live, head):
    """Does the sentence `s` name waiting questions (`live`: id -> its stored texts) and say nothing else? A title in front of
    them (`head`: "Waiting for Ve: Q1") is no other word."""
    s = MARKUP.sub("", ITEM.sub("", s, count=1))
    title, colon, rest = s.partition(":")
    if colon and head.match(title.lower().strip(" #") + ":"):
        s = rest
    s = NAMED.sub(lambda m: m.group(2) if m.group(1).lower() in _words(live.get(m.group(2), ())) else m.group(), s)
    ids = [m for m in NAMES.finditer(s) if m.group() in live]
    if not ids:
        return False
    first = live[ids[0].group()]
    out = s[:ids[0].start()]
    if out.strip(" ,:-–—(").lower() in {MARKUP.sub("", t).lower() for t in first}:       # "Which name, Q2?"
        out = ""
    for m, after in zip(ids, ids[1:] + [None]):
        out += "\x00" + _own(s[m.end():after.start() if after else len(s)], live[m.group()])
    return not re.search(r"\w", PHRASES.sub("|", NUMBERED.sub("|", out)))


def _goes_on(lines, i, gone):
    """Has the list item in line `i` more text below it that was not taken out (`gone`)? As the hook reads a list: the next
    lines up to an empty one, another item or a heading, and after an empty line what stands deeper than the item."""
    deep, empty = len(lines[i]) - len(lines[i].lstrip()), False
    for k in range(i + 1, len(lines)):
        line = lines[k]
        if k in gone:
            if ITEM.match(line):
                return False
        elif not line.strip():
            empty = True
        elif ITEM.match(line) or re.match(r"\s{0,3}#{1,6} ", line) or empty and len(line) - len(line.lstrip()) <= deep:
            return False
        elif BLOCK.match(line) or re.search(r"\w", line):
            return True
        else:                                                    # "---"
            return False
    return False


def without_queued(text, head, waiting):
    """`text` without the sentences that only name a question waiting in the queue (`waiting(names)`: id -> its entry),
    and without a list's title (`head`: the pattern) of which nothing else is left. An item that goes on with something else
    in its next lines stays. The rest is judged as ever."""
    try:
        named = set(NAMES.findall(text))
        live = {q: _texts(e) for q, e in waiting(named).items()} if named else {}
        if not live:
            return text
        lines, gone = text.split("\n"), set()
        was = list(lines)
        for i, line in enumerate(lines):
            parts = SENTENCE.split(line)
            left = [s for s in parts if not only_names(s, live, head)]
            if len(left) != len(parts):
                lines[i] = " ".join(left)
                if not NUMBERED.sub("", ITEM.sub("", lines[i])).strip(" -*_"):
                    gone.add(i)
        lines = [was[i] if i in gone else line for i, line in enumerate(lines)]
        gone -= {i for i in gone if ITEM.match(was[i]) and _goes_on(lines, i, gone)}
        lines = ["" if i in gone else line for i, line in enumerate(lines)]
        for i, line in enumerate(lines):
            if i in gone or not line.strip() or not head.match(line.lower().strip().lstrip("#* ")):
                continue
            below = [k for k in range(i + 1, len(lines)) if k in gone or lines[k].strip()]
            left = next((lines[k] for k in below if k not in gone), "")
            if below and below[0] in gone and not ITEM.match(left) and not BLOCK.match(left):
                lines[i] = ""
        return "\n".join(lines)
    except Exception:  # noqa: BLE001 - judged whole
        return text


# --- the question at the review cap (`workflow_file.rounds_ask`) -------------------------------------------------------
def rounds_question(title, n, found, more):
    """(text, options, parks) for Ve after `n` review rounds. `found`: {"high" | "medium" | "low": findings of the last one}, None:
    not readable. `more`: one more review is recommended and first, else the merge."""
    if found is None:
        said = "Không đọc được lần review cuối đã tìm thấy gì."
    elif not sum(found.values()):
        said = "Lần review cuối không tìm thấy lỗi nào."
    else:
        said = (f"Lần review cuối tìm thấy {found.get('high', 0)} lỗi nghiêm trọng, {found.get('medium', 0)} lỗi trung bình, "
                f"{found.get('low', 0)} lỗi nhẹ.")
    text = (f"Task \"{title}\" đã qua {n} vòng review, mức tối đa repo cho phép khi chưa hỏi bạn, mà những thay đổi cuối vẫn cần "
            f"thêm một lần review. {said} Bạn muốn làm gì?")
    options = [{"label": "Review thêm một lần", "description": "Một lượt review nữa rồi mới merge; tốn thêm thời gian, có thể "
                                                              "phát sinh thêm lượt sửa."},
               {"label": "Merge như hiện tại", "description": "Merge mà không review những thay đổi cuối; lỗi còn sót sẽ vào main."},
               {"label": "Dừng task tại đây", "description": "Không merge; phần đã làm không vào main, mục tiêu của task chưa đạt."}]
    if not more:
        options[:2] = options[1::-1]
    options[0]["label"] += " (Recommended)"
    return text, options, "Việc merge của task này đang chờ câu trả lời."
