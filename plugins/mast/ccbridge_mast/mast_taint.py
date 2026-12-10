# -*- coding: utf-8 -*-
"""Taint marking of a --mast task's reports (`ccbridge digest` / `ccbridge result`).

Mast keeps one taint store per gateway session: keyed fingerprints of every untrusted (sample-derived) tool
result, saved as <run>/mast/audit/<session>.taint (key beside it, `.taint.key`). A worker that copies sample
text into its report would carry injected instructions on to the orchestrator; marking wraps every such span
in Mast's `⟦untrusted-quote src=… token=…⟧…⟦/untrusted-quote token=…⟧` markers, so the orchestrator sees which
words came from the sample. ccbridge calls the `mast` CLI only (never imports mast), each call with a timeout:

  mast taint scan --store <S> --json <text file>     per store: the spans (offsets, sources)
  mast taint mark --store <S> <text file> -o <out>   when one store has spans: Mast's own output, verbatim

When spans come from several stores (several sessions), `mast taint mark` (one --store) cannot mark them in
one call, and marking store by store would escape the earlier markers; the merged spans are then rendered with
`render`, a standard-library port of mark_text's marked form (Mast, Apache-2.0: mast/taint/mark.py; the form is
specified in ~/mast/docs/TAINT.md, "Marked form"), one token per call like mark_text.

A header line says how many spans were marked (`result`: all strings, keys included, joined and scanned once
per store; one overall deadline of 2 x mast_timeout for all calls, the first failure stops the rest). No store, no binary, a timeout or a Mast error: the text is
returned unchanged and the header says why (never silently unmarked)."""
import glob
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import unicodedata

from ccbridge import config, tasks

from . import mast, mast_guard

TIMEOUT = 30            # seconds per mast call (config `mast_timeout`)
OPEN, CLOSE, HY = "\u27e6", "\u27e7", "\u2010"


# --- which stores --------------------------------------------------------------------------------------------
def mast_info(job):
    """-> (the mast fields of the job's task or of the bare job, the mast dir) or (None, None) without --mast."""
    m = job.meta
    tid = m.get("task")
    if m.get("mast") and not tid:     # a task job's meta mast mirrors task.json (G-9 T29): the task decides
        return m["mast"], m.get("mast_dir")
    if tid:
        try:
            d = tasks.resolve(tid).data
        except Exception:     # a task removed since: the job alone decides
            return None, None
        if d.get("mast"):
            return d["mast"], d.get("mast_dir")
    return None, None


def stores(mdir):
    """The per-session taint stores under <mast dir>/audit (their keys are `<store>.key`, not matched)."""
    return sorted(glob.glob(os.path.join(glob.escape(mdir), "audit", "*.taint"))) if mdir else []


# --- the CLI calls -----------------------------------------------------------------------------------------
class MarkError(Exception):
    pass


def _run(argv, timeout):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           encoding="utf-8", errors="surrogateescape")
    except subprocess.TimeoutExpired:
        raise MarkError(f"`mast {argv[1]} {argv[2]}` timed out after {timeout:g} s")
    except OSError as e:
        raise MarkError(f"cannot run {argv[0]}: {e.strerror or e}")
    if p.returncode not in (0, 1):     # 0 nothing found, 1 tainted spans found, 2 (anything else) an error
        raise MarkError(f"`mast {argv[1]} {argv[2]}` exited {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p


def scan(binary, store, path, timeout=TIMEOUT):
    p = _run([binary, "taint", "scan", "--store", store, "--json", path], timeout)
    try:
        doc = json.loads(p.stdout)
        return [(int(s["start"]), int(s["end"]), tuple(str(x) for x in s.get("sources") or ())) for s in doc["spans"]]
    except (ValueError, KeyError, TypeError) as e:
        raise MarkError(f"`mast taint scan` printed no span list ({type(e).__name__})")


def merge(spans):
    """Sorted, overlapping or touching spans joined (sources in first-seen order) -> non-overlapping spans."""
    out = []
    for start, end, src in sorted(spans):
        if out and start <= out[-1][1]:
            s0, e0, src0 = out[-1]
            out[-1] = (s0, max(e0, end), src0 + tuple(x for x in src if x not in src0))
        else:
            out.append((start, end, src))
    return out


# --- mark_text's marked form (port, see the module docstring) ----------------------------------------------
_ESCAPE_CATS = {"Cc", "Cf", "Zl", "Zp", "Cs", "Co"}
_ESCAPE_EXTRA = {0x27E6, 0x27E7, 0x301A, 0x301B, 0x034F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800,
                 *range(0xFE00, 0xFE10), *range(0xE0100, 0xE01F0), *range(0x180B, 0x1810)}
_KEEP = {0x09, 0x0A}
_OUTSIDE_RE = re.compile(r"\\(?=u\{)|[\u27e6\u27e7]")
_SRC_OK = re.compile(r"[A-Za-z0-9._:#/@=~\-]")
_CONTENT_RE = None


def _content_re():
    global _CONTENT_RE
    if _CONTENT_RE is None:
        ranges, start = [], None
        for cp in range(sys.maxunicode + 2):
            ok = cp <= sys.maxunicode and cp not in _KEEP and (
                cp in _ESCAPE_EXTRA or unicodedata.category(chr(cp)) in _ESCAPE_CATS)
            if ok and start is None:
                start = cp
            elif not ok and start is not None:
                ranges.append((start, cp - 1))
                start = None
        cls = "".join(f"\\U{a:08x}" if a == b else f"\\U{a:08x}-\\U{b:08x}" for a, b in ranges)
        _CONTENT_RE = re.compile(r"\\(?=u\{)|(?i:untrusted)[-\u2010](?i:quote)|[" + cls + "]")
    return _CONTENT_RE


def _esc(c):
    return "\\u{%04X}" % ord(c)


def _content_sub(m):
    s = m.group()
    if len(s) == 1:
        return _esc(s)
    return s[:9] + (HY if s[9] == "-" else _esc(HY)) + s[10:]


def escape_content(s):
    return _content_re().sub(_content_sub, s)


def escape_outside(s):
    return _OUTSIDE_RE.sub(lambda m: _esc(m.group()), s)


def _render_src(sources):
    first = sources[0] if sources else "unknown"
    out = "".join(c if _SRC_OK.match(c) else _esc(c) for c in first) or "unknown"
    return out + (f"+{len(sources) - 1}" if len(sources) > 1 else "")


def render(text, spans, token=None):
    """`text` with each (start, end, sources) span (sorted, non-overlapping) wrapped like mark_text does."""
    token = token or secrets.token_hex(4)
    out, pos = [], 0
    for start, end, src in spans:
        if not (pos <= start < end <= len(text)):
            raise MarkError(f"span {start}-{end} is not inside the text or overlaps the one before")
        out += [escape_outside(text[pos:start]), f"{OPEN}untrusted-quote src={_render_src(src)} token={token}{CLOSE}",
                escape_content(text[start:end]), f"{OPEN}/untrusted-quote token={token}{CLOSE}"]
        pos = end
    out.append(escape_outside(text[pos:]))
    return "".join(out)


# --- marking a report -------------------------------------------------------------------------------------
class _Deadline:
    """One overall deadline for all mast calls of one `digest` / `result` (2 x mast_timeout); each call gets
    what is left of it, at most mast_timeout."""
    def __init__(self, timeout):
        self.timeout, self.end = timeout, time.monotonic() + 2 * timeout

    def left(self):
        left = min(self.timeout, self.end - time.monotonic())
        if left <= 0:
            raise MarkError(f"the overall deadline of {2 * self.timeout:g} s ran out")
        return left


def _find(src, info, mdir, timeout):
    """-> (binary, stores found, [(store, spans)] with spans) for the text in file `src`; raises _Unmarked
    (no store / no binary) or MarkError (the first failing call stops the rest)."""
    found = stores(mdir)
    if not found:
        where = os.path.join(mdir, "audit") if mdir else "(no mast dir recorded: the task has not started)"
        raise _Unmarked(f"[mast] no taint store in {where}: nothing marked (no lab tool output was fingerprinted yet)")
    binary = (info or {}).get("bin") or mast.find_bin(config.load())
    if not mast.is_executable(binary):
        raise _Unmarked(f"[mast] NOT MARKED: the mast CLI {binary} is not an executable file ({len(found)} taint store(s))")
    dl = _Deadline(timeout)
    try:
        hit = [(s, sp) for s, sp in ((s, scan(binary, s, src, dl.left())) for s in found) if sp]
    except MarkError as e:
        raise _Unmarked(f"[mast] NOT MARKED: {e} ({len(found)} taint store(s))")
    return binary, found, hit, dl


class _Unmarked(Exception):
    pass


def _timeout(timeout):
    return timeout or config.load().get("mast_timeout") or TIMEOUT


def _with_checks(ctx, mdir, header):
    """The integrity lines (mast_guard) before the header; a store gone replaces "nothing fingerprinted yet"."""
    if ctx is None:
        return header
    store, warn = mast_guard.problems(ctx, mdir)
    if store and header.startswith("[mast] no taint store"):
        header = None
    return "\n".join(x for x in [store] + warn + [header] if x)


def mark(text, info, mdir, timeout=None, ctx=None):
    """-> (text with sample-derived spans marked, the header line(s)). Unchanged text when nothing can be marked."""
    timeout = _timeout(timeout)
    try:
        with tempfile.TemporaryDirectory(prefix="ccbridge-mast-") as tmp:
            src = os.path.join(tmp, "report.txt")
            with open(src, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(text)
            binary, found, hit, dl = _find(src, info, mdir, timeout)
            if not hit:
                return text, _with_checks(ctx, mdir, f"[mast] 0 spans marked: no sample-derived text found "
                                                     f"({len(found)} taint store(s))")
            try:
                if len(hit) == 1:
                    store, spans = hit[0]
                    out = os.path.join(tmp, "marked.txt")
                    _run([binary, "taint", "mark", "--store", store, src, "-o", out], dl.left())
                    with open(out, encoding="utf-8", errors="surrogateescape") as fh:
                        marked = fh.read()
                else:
                    spans = merge([x for _, sp in hit for x in sp])
                    marked = render(text, spans)
            except MarkError as e:
                raise _Unmarked(f"[mast] NOT MARKED: {e} ({len(found)} taint store(s))")
    except _Unmarked as e:
        return text, _with_checks(ctx, mdir, str(e))
    chars = sum(e - s for s, e, _ in spans)
    return marked, _with_checks(ctx, mdir, f"[mast] {len(spans)} span(s) of sample-derived text marked ({chars} "
                                           f"chars, ⟦untrusted-quote⟧ markers) from {len(hit)} of {len(found)} "
                                           "taint store(s)")


def mark_job_text(job, text, timeout=None):
    """digest: the header line(s), then the marked text; a job without --mast: the text unchanged."""
    info, mdir = mast_info(job)
    if not info:
        return text
    marked, header = mark(text, info, mdir, timeout, mast_guard.context(job))
    return header + "\n" + marked


def mark_task_text(task, text, timeout=None):
    """questions / problems: worker text read from a --mast task's ledger, a header line first; else unchanged."""
    d = task.data
    if not d.get("mast"):
        return text
    marked, header = mark(text, d["mast"], d.get("mast_dir"), timeout, mast_guard.task_context(task))
    return header + "\n" + marked


SEP = "\n\n"


def _strings(v, out):
    """Every string of a JSON value, dict keys included, in document order."""
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(k, str):
                out.append(k)
            _strings(x, out)
    elif isinstance(v, list):
        for x in v:
            _strings(x, out)
    elif isinstance(v, str):
        out.append(v)


def mark_result(job, result, timeout=None):
    """result: -> (header line(s) or None, the result with its strings marked, keys and values alike, still valid
    JSON once dumped). All strings are joined into one text and scanned once per store (one overall deadline);
    the spans found are cut at each string's ends and rendered per string, one token for the whole result."""
    info, mdir = mast_info(job)
    if not info:
        return None, result
    ctx, strs = mast_guard.context(job), []
    _strings(result, strs)
    uniq = list(dict.fromkeys(s for s in strs if s))
    text, offs, pos = SEP.join(uniq), [], 0
    for s in uniq:
        offs.append(pos)
        pos += len(s) + len(SEP)
    try:
        with tempfile.TemporaryDirectory(prefix="ccbridge-mast-") as tmp:
            src = os.path.join(tmp, "result.txt")
            with open(src, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(text)
            _, found, hit, _ = _find(src, info, mdir, _timeout(timeout))
        spans, token, marked, n = merge([x for _, sp in hit for x in sp]), secrets.token_hex(4), {}, 0
        for s, off in zip(uniq, offs):
            mine = [(max(a, off) - off, min(b, off + len(s)) - off, src_)
                    for a, b, src_ in spans if a < off + len(s) and b > off]
            if mine:
                marked[s] = render(s, mine, token)
                n += len(mine)
    except _Unmarked as e:
        return _with_checks(ctx, mdir, str(e)), result
    except MarkError as e:
        return _with_checks(ctx, mdir, f"[mast] NOT MARKED: {e}"), result

    def walk(v):
        if isinstance(v, dict):
            return {(marked.get(k, k) if isinstance(k, str) else k): walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return marked.get(v, v) if isinstance(v, str) else v
    return _with_checks(ctx, mdir, f"[mast] {n} span(s) of sample-derived text marked in the result's strings (values "
                                   f"and keys, {len(uniq)} distinct) from {len(hit)} of {len(found)} taint store(s)"), walk(result)
