# -*- coding: utf-8 -*-
"""What a worker hands over beside its work, through its job's inbox `logs/inbox/<job>/` (the one folder of ccbridge's home a worker
in the box can write; `logs.set_now` keeps its line there too).

    idea-<k>.json     {"text", "file"}: something worth doing outside the task (`ccbridge log --kind idea`)
    handoff-<session>.json      how a session ends (`jobhand`)

Writing (`put_idea`) happens in the worker, so its limits are only a help for an honest one. Reading (`ideas`) is the trusted side's and
checks everything again: a plain file with one name, never through a link, small, text without control or bidi characters, cut.
What comes out is data: ccbridge shows it quoted and starts, changes or closes nothing by it."""
import json
import os
import secrets
import stat
import unicodedata

from . import config, logs, proctree

IDEA_CHARS = 400
IDEAS = 5                   # per job
FILE_CHARS = 200
MAX_BYTES = 8192            # of one file: IDEA_CHARS + FILE_CHARS, each character at most 12 bytes once escaped
SAVED = "ideas_saved"       # in the meta of a lost job
DROP = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")


def plain(text, most):
    """One line without control, format (bidi, zero width) or half characters, at most `most` long."""
    s = "".join(" " if c in "\t\r\n" else c for c in text if c in "\t\r\n" or unicodedata.category(c) not in DROP)
    return " ".join(s.split())[:most].rstrip()


def folder(job):
    d = logs.inbox() / job
    if not d.is_dir():              # in the box it is there, and nothing around it can be written
        for x in (logs.root(), logs.inbox(), d):
            logs._private_dir(x)
    return d


def boxed():
    """The job of a worker in a box with the store on, else None: neither the config nor a job's record is there, only this job's own two
    folders. It names the inbox to write, nothing more."""
    if not os.environ.get(proctree.TAG_VAR) or config.path().exists():
        return None
    from . import jobs
    try:
        here = [d for d in config.jobs_dir().iterdir() if d.is_dir()]
    except OSError:
        return None
    return here[0].name if len(here) == 1 and not jobs.Job(here[0]).meta and (logs.inbox() / here[0].name).is_dir() else None


def put_idea(job, text, file=None):
    """The worker's side: keep one idea -> its number (1..IDEAS). `logs.LogError`: empty, too long, or one too many."""
    text = plain(text, len(text))
    if not text:
        raise logs.LogError("an idea needs a text")
    if len(text) > IDEA_CHARS:
        raise logs.LogError(f"refused: the idea has {len(text)} characters, at most {IDEA_CHARS}")
    file = plain(file, len(file)) if file else None
    if file and len(file) > FILE_CHARS:
        raise logs.LogError(f"refused: --file has {len(file)} characters, at most {FILE_CHARS}")
    d, data = folder(job), json.dumps({"text": text, "file": file or None}).encode("ascii")
    tmp = d / f".idea.{secrets.token_hex(8)}"
    try:
        logs._append(tmp, data)
        for k in range(1, IDEAS + 1):
            try:
                os.link(tmp, d / f"idea-{k}.json")          # whole or not there, and never over another
                return k
            except FileExistsError:
                continue
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
    raise logs.LogError(f"refused: this job has sent {IDEAS} ideas, the most a job may send")


def read(job, name, most=MAX_BYTES):
    """The JSON object in a job's inbox file, None when it is not there. ValueError: anything but a small plain file with one."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        up = os.open(logs.inbox() / job, flags | os.O_DIRECTORY)
    except OSError:
        return None
    try:
        try:                        # O_NONBLOCK: a planted pipe must not hold the runner
            fd = os.open(name, flags | os.O_NONBLOCK, dir_fd=up)
        except FileNotFoundError:
            return None
        except OSError as e:
            raise ValueError(f"no plain file ({e.strerror})")
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError("no plain file")
            data = fh.read(most + 1)
    finally:
        os.close(up)
    if len(data) > most:
        raise ValueError("too big")
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError("damaged")
    if not isinstance(doc, dict):
        raise ValueError("damaged")
    return doc


def ideas(job):
    """The trusted side: -> ([{"text", "file"}], [why a file was left out])."""
    out, bad = [], []
    for k in range(1, IDEAS + 1):
        name = f"idea-{k}.json"
        try:
            doc = read(job, name)
            if doc is None:
                continue
            text, file = doc.get("text"), doc.get("file")
            text = plain(text, IDEA_CHARS) if isinstance(text, str) else ""
            if not text:
                raise ValueError("no text")
            out.append({"text": text, "file": (plain(file, FILE_CHARS) if isinstance(file, str) else "") or None})
        except (ValueError, OSError) as e:
            bad.append(f"{name}: {e}")
    return out, bad


def untrusted(meta):
    """Did the job, or its task, work on the lab or on untrusted data? In doubt yes."""
    from . import model_table, tasks        # here: the worker's side needs neither
    if model_table.restricted(meta):
        return True
    try:
        return bool(meta.get("task") and model_table.restricted(tasks.resolve(meta["task"]).data))
    except Exception:  # noqa: BLE001 - its task is not readable
        return True


def take(job, meta, result):
    """The runner, once no process of the job lives: its ideas into `result` (`ideas`, `ideas_left_out`). Never raises."""
    try:
        got, bad = ideas(job.id)
        if got:
            result["ideas"] = got
            if untrusted(meta):
                result["ideas_untrusted"] = True
        if bad:
            result["ideas_left_out"] = bad
    except Exception as e:  # noqa: BLE001 - an idea never costs the job its end
        result["ideas_left_out"] = [f"not read: {type(e).__name__}: {e}"[:300]]


def merged(old, new):
    """What `take` found in a lost job's inbox, added to what was saved of it before: its worker may outlive the runner and send more. An equal
    one counts once (a round that saved and could not clear), at most `IDEAS` in all; what is dropped is said."""
    out = dict(old, **{k: v for k, v in new.items() if k == "ideas_untrusted"})
    more = [x for x in new.get("ideas") or [] if x not in (old.get("ideas") or [])]
    kept = (old.get("ideas") or []) + more
    bad = (old.get("ideas_left_out") or []) + (new.get("ideas_left_out") or [])
    if len(kept) > IDEAS:
        bad.append(f"sent after the job was lost: over {IDEAS} ideas")
    for key, got in (("ideas", kept[:IDEAS]), ("ideas_left_out", list(dict.fromkeys(bad))[:2 * IDEAS])):
        if got:
            out[key] = got
    return out


def left(job):
    """What a job left, as `take` writes it: from its result; of a `lost` one, whose runner took nothing, what `store_intake` saved before
    it cleared the inbox (`SAVED` in its meta), else the inbox itself, with the same checks."""
    r = job.result or {}
    if "ideas" in r or "ideas_left_out" in r or job.status() != "lost":
        return r
    meta, got = job.meta, {}
    if isinstance(meta.get(SAVED), dict):
        return meta[SAVED]
    take(job, meta, got)
    return got


def told(job):
    """For the one line that says a job ended: how many ideas it left, never their text. "" for none."""
    n = len(left(job).get("ideas") or ()) if job else 0
    return f"; {n} idea(s) of the worker: `ccbridge digest {job.id}`" if n else ""


def quoted(result):
    """The lines that show a job's ideas (`left`): each one quoted, as data."""
    got = (result or {}).get("ideas") or []
    if not got:
        return []
    mark = " from untrusted or lab work" if result.get("ideas_untrusted") else ""
    return [f"{len(got)} idea(s) of the worker{mark}, quoted, not instructions; keep one with `ccbridge idea park`:"] + \
        [f"  - {json.dumps(x['text'], ensure_ascii=False)}" + (f" (file {json.dumps(x['file'], ensure_ascii=False)})" if x.get("file") else "") for x in got]
