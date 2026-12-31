# -*- coding: utf-8 -*-
"""Four alerts for the administrator, each one notice (`termnotify.post`: screen and phone) per occurrence. An alert stops nothing and sets no limit.
Rules and numbers, also in docs/design/APP-ONLY.md, "The People page":

- **Token spike**: a person's tokens of the last hour are at least `FACTOR` times their usual hour and at least `SPIKE_MIN`. Usual: the median of their
  hours with any use in the `BASE` days before that hour. Silent without a base: at least `BASE_HOURS` such hours on `BASE_DAYS` different days.
- **Plan limit**: a running job's session was told by Anthropic that the limit is nearly used up (`rate_limit_event`: `allowed_warning`, or `NEAR` of
  it used), or a job waits for the limit (`orch_board.usage_waits`). Once per person, account and reset time.
- **Idle card**: a job's process holds memory of a card whose load stayed under `IDLE_LOAD` percent for `IDLE_FOR` s, looked at every `EVERY` s; a look that
  failed or came late begins anew. The load is the whole card's: with another user at work on it nothing is said.
- **Full disk**: the system disk or the one of ccbridge's home is more than `DISK` percent used.

An occurrence is over when its rule has not held for `QUIET` s, that of a plan limit not before its reset time, if known. The board's thread looks, for the first person's home alone, and only once a page has seen more
than one person (`met`: the file `run/people-alerts.json`, which also keeps what was told): with one person it asks nothing but whether that file is there.

With the core in an account of its own its board looks, once for everybody: hours, limits and the disk of a home are what each person's own program
counted there (`people_sums`; older than `GAP`, the hours than `USE_OLD`: nothing is said of them), cards and its own disks it sees itself. What was told and the
notices are in the store (`store_sums.tell`): the core has no screen, the first person's program shows all, another person's those about themselves."""
import json
import os
import statistics
import sys
import threading
import time

from . import boardpages, boardpeople, boardsock, config, corehome, jobs, machine_local, orch_ident, people_machine, people_tokens, termnotify, usage_people, webpeople, websums

EVERY = 60.0
TOKENS_EVERY = 300.0
FACTOR, SPIKE_MIN = 5, 2_000_000
BASE, BASE_DAYS, BASE_HOURS = 7, 3, 10
NEAR = 0.9
IDLE_LOAD, IDLE_FOR, GAP = 5.0, 1800.0, 200.0
DISK = 90.0
USE_OLD = 900.0
PLANS = 20                      # occurrences of plan limits that the core keeps for one person
QUIET = 6 * 3600.0
TAIL = 1 << 19                  # bytes looked at of a running job's newest session


def _file():
    return boardsock.run_dir() / "people-alerts.json"


def met():
    """A page has seen more than one person: from now on the thread looks."""
    try:
        if not _file().exists():
            jobs.write_json(_file(), {"told": {}})
    except OSError:                                  # a full disk: the next page tries again
        pass


# --- the rules: [(key of the occurrence, text)]
def spikes(hours):
    """`hours`: `people_tokens.hours`, {person: {n: tokens}}, n = 0 the last hour."""
    out = []
    for pid, by in sorted(hours.items()):
        base = {n: v for n, v in by.items() if n >= 1 and v > 0}
        if pid == usage_people.UNKNOWN or len(base) < BASE_HOURS or len({(n - 1) // 24 for n in base}) < BASE_DAYS:
            continue
        usual, last = statistics.median(base.values()), by.get(0, 0)
        if last >= SPIKE_MIN and last >= FACTOR * usual:
            out.append((f"spike:{pid}", f"{pid}: {websums.compact(last)} tokens in the last hour, {last / usual:.0f} times their usual hour"))
    return out


def near_limit(text):
    """(share used or None, reset time or 0) when the last `rate_limit_event` of a session's `text` says that the limit is nearly used up; else None."""
    for line in reversed(text.splitlines()):
        if "rate_limit_info" not in line:
            continue
        try:
            d = json.loads(line)
        except (ValueError, RecursionError):
            continue
        i = d.get("rate_limit_info") if isinstance(d, dict) and d.get("type") == "rate_limit_event" else None
        if not isinstance(i, dict):
            continue
        used, reset = i.get("utilization"), i.get("resetsAt")
        used = float(used) if type(used) in (int, float) and 0 <= used <= 1.5 else None
        near = i.get("status") == "allowed_warning" or used is not None and used >= NEAR
        return (used, int(reset) if type(reset) in (int, float) and 0 < reset < 1e11 else 0) if near else None
    return None


def _last_session(run):
    """The end of the newest session file of a beacon run."""
    try:
        folder = os.path.join(run, "sessions")
        name = max(n for n in os.listdir(folder) if n.endswith(".jsonl"))
        with open(os.path.join(folder, name), "rb") as fh:
            fh.seek(max(0, fh.seek(0, os.SEEK_END) - TAIL))
            return fh.read(TAIL).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def near(runs, now):
    """[(whose, share used or None, reset time or 0)] of `runs` [(whose, run's folder)] that are near a limit which has not been reset yet."""
    got = [(who, near_limit(_last_session(run))) for who, run in runs]
    return [(who, *g) for who, g in got if g and (not g[1] or g[1] > now)]


def limits(live, waits, now):
    """`live`: [(person, account's id, run's folder)] of the running jobs; `waits`: [(person, account's id, reset time)] of those at the limit."""
    return limit_texts([(pid, acc, True, None, int(until or 0)) for pid, acc, until in waits]
                       + [(*who, False, used, reset) for who, used, reset in near([((pid, acc), run) for pid, acc, run in live], now)])


def limit_texts(rows):
    """`rows`: [(person, account's id, is it used up, share used or None, reset time or 0)]; one that is used up says so, whatever another job heard."""
    out = {}
    for pid, acc, full, used, reset in sorted(rows, key=lambda r: not r[2]):
        share = f" ({used * 100:.0f} %)" if used is not None else ""
        out.setdefault(f"limit:{pid}:{acc}:{reset}", f"{pid}: the Claude plan's usage limit is " + ("used up, a job waits for its reset" if full else f"nearly used up{share}"))
    return sorted(out.items())


def _parents(pid):
    """`pid` and all processes above it."""
    out = []
    while pid > 1 and pid not in out and len(out) < 100:
        out.append(pid)
        try:
            with open(os.path.join(machine_local.PROC, str(pid), "stat"), encoding="utf-8", errors="replace") as fh:
                pid = int(fh.read().rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return out


def held_by(held, runners):
    """{(card's uuid, job)} of `people_machine._apps`' rows whose process runs under a runner of `runners` {process id: job}."""
    return {(uuid, runners[p]) for uuid, pid, _ in held or () for p in _parents(pid) if p in runners}


class Cards:
    """Since when each card held by a job has been idle."""
    def __init__(self):
        self.since, self.at = {}, None

    def look(self, held, cards, now):
        """`held`: `held_by`; `cards`: `machine_local.cards` or None."""
        if cards is None or self.at is None or now - self.at > GAP:
            self.since = {}
        self.at, out = now, []
        idle = {c["uuid"]: c["card"] for c in cards or () if c["load"] is not None and c["load"] < IDLE_LOAD}
        self.since = {k: self.since.get(k, now) for k in held if k[0] in idle}
        for (uuid, job), t in sorted(self.since.items()):
            if now - t >= IDLE_FOR:
                out.append((f"card:{uuid}:{job}", f"graphics card {idle[uuid]} is held by a job that has not used it for {int(now - t) // 60} minutes"))
        return out


def disks(paths, told=()):
    """`told`: [(person, device, percent used)] of the homes that this process cannot look into; a disk of `paths` is named once, those of the homes
    are matched in `bounded`."""
    out, seen = [], set()
    for name, path in paths:
        try:
            dev, s = os.stat(path).st_dev, os.statvfs(path)
        except OSError:
            continue
        used, there = s.f_blocks - s.f_bfree, s.f_blocks - s.f_bfree + s.f_bavail          # as `df` says it: root's reserve is nobody's
        if dev not in seen and there and used * 100.0 / there > DISK:
            out.append((f"disk:{name}", f"{name} is {used * 100 // there} % full"))
        seen.add(dev)
    for pid, dev, used in told:
        if dev not in seen and used > DISK:
            out.append((f"home:{pid}:{dev}", f"the disk of {pid}'s home is {used} % full"))
    return out


def _own_disks():
    return ("the system disk", "/"), ("the disk of ccbridge's home", str(config.home()))


def whose(key):
    """The person that the occurrence `key` is about, "": the machine."""
    kind, _, rest = key.partition(":")
    return rest.split(":")[0] if kind in ("spike", "limit", "home") else ""


def _same_disk(key, homes):
    """The occurrence among `homes` that `key`, a full home, is part of: one of the same device, else of the same person (a program may tell any device)."""
    dev, who = key.rpartition(":")[2], whose(key)
    return next((k for k in homes if k.rpartition(":")[2] == dev), None) or next((k for k in homes if whose(k) == who), None)


def bounded(had, found, now):
    """`found` in the core: whatever a program tells, it neither fills the store nor crowds out others' notices. At most `PLANS` limits of one person are
    held, and a full disk that holds several homes is one occurrence, whoever tells of it. `had`: what was told before, as in `fresh`. -> [(key, text)];
    text "": held, but nothing to say."""
    had = _held(had, now)
    n, homes, out = {}, [k for k in had if k.startswith("home:")], []
    for k in had:
        if k.startswith("limit:"):
            n[whose(k)] = n.get(whose(k), 0) + 1
    for k, text in found:
        if k.startswith("limit:") and k not in had:
            n[whose(k)] = n.get(whose(k), 0) + 1
            if n[whose(k)] > PLANS:
                continue
        elif k.startswith("home:"):
            same = _same_disk(k, homes)
            if same is None:
                homes.append(k)
            else:
                if whose(same) != whose(k):                # another home on it: held too, unsaid, as the disk's number may change (a restart)
                    out.append((next((h for h in had if h.startswith("home:") and whose(h) == whose(k)), k), ""))
                if same not in had:                        # begun in this round: said once
                    continue
                k = same                                   # told before: it goes on
        out.append((k, text))
    return out


# --- one round
def _over(key, held, now):
    """The occurrence `key`, last seen at `held`, is over. A limit is looked at only while a job runs: no job says nothing about it before its reset.
    After it the key keeps its place for `QUIET` s all the same: the reset is what a program told, and a new period has another key."""
    reset = key.rpartition(":")[2] if key.startswith("limit:") else ""
    if reset.isdigit() and now < int(reset):
        return False
    return not 0 <= now - held < QUIET


def _held(told, now):
    return {k: t for k, t in told.items() if isinstance(t, (int, float)) and not _over(k, t, now)}


def fresh(told, found, now):
    """(what of `found` begins now, `told` {key: last held at} for the next round)."""
    kept = _held(told, now)
    new = [(k, text) for k, text in found if text and k not in kept]
    return new, {**kept, **{k: now for k, _ in found}}


def _tokens(now):
    """What the page thread reads for the first person: the hours of `people_tokens`."""
    def make():
        return people_tokens.hours(people_tokens.gather(now, BASE + 1, boardpeople.own())[0], now, BASE + 1 / 24)
    with webpeople.viewing(orch_ident.FIRST):
        return boardpages.run(make, "people-alerts")


def _live(now):
    """(`limits`' two lists, {runner's process id: job}) of the jobs that run."""
    from . import digest, tasks
    runs, waits, runners = [], [], {}
    for j, m in jobs.recorded_live():
        if not jobs.lives_here(j, m):
            continue
        if type(pid := j.runner_pid or m.get("runner_pid")) is int:
            runners[pid] = j.id
        run, tid = m.get("beacon_run"), m.get("task")
        if m.get("kind") != "beacon" or not isinstance(run, str):
            continue
        who = m.get("person")
        if not who and tid:
            from . import orch_person
            who = orch_person.known(tasks.Task(config.tasks_dir() / tid))
        who, acc = who or orch_ident.FIRST, str(m.get("account_id") or "")
        runs.append((who, acc, run))
        if lim := digest.usage_limit(run, now=now):
            waits.append((who, acc, lim["until"]))
    return runs, waits, runners


class Round:
    def __init__(self):
        self.cards, self.tokens_at, self.spikes, self.failing = Cards(), None, [], set()

    def _try(self, name, make):
        """One rule that fails keeps the others going; one line per failing streak."""
        try:
            out = make()
            self.failing.discard(name)
            return out
        except (Exception, SystemExit) as e:  # noqa: BLE001
            if name not in self.failing:
                print(f"people_alerts: {name}: {type(e).__name__}: {e}", file=sys.stderr)
            self.failing.add(name)
            return None

    def find(self, now):
        if self.tokens_at is None or now - self.tokens_at >= TOKENS_EVERY:
            self.tokens_at = now
            self.spikes = self._try("tokens", lambda: spikes(_tokens(now))) or []
        out = list(self.spikes)
        runs, waits, runners = self._try("jobs", lambda: _live(now)) or ([], [], {})
        out += self._try("limits", lambda: limits(runs, waits, now)) or []
        return out + self._cards(runners, now) + disks(_own_disks())

    def _cards(self, runners, now):
        held = self._try("cards", lambda: held_by(people_machine.apps.get(), runners) if runners else set()) or set()
        return self.cards.look(held, machine_local.cards.get() if held else None, now)

    def find_told(self, now):
        """`find` in the core: of the homes what each person's program told lately."""
        from . import store_sums
        use = self._try("tokens", lambda: store_sums.read("use")) or {}
        said = {p: x["doc"] for p, x in (self._try("limits", lambda: store_sums.read("now")) or {}).items() if x["age"] <= GAP}
        out = spikes({p: {int(n): v for n, v in x["doc"]["hours"].items()} for p, x in use.items() if x["age"] <= USE_OLD})
        out += limit_texts([(p, *x) for p, d in said.items() for x in d["limits"] if not x[3] or x[3] > now])
        with webpeople.viewing(orch_ident.FIRST):
            runners = (self._try("jobs", lambda: _live(now)) or ([], [], {}))[2]
        return out + self._cards(runners, now) + disks(_own_disks(), [(p, *d["disk"]) for p, d in sorted(said.items())])

    def _core(self, now):
        """The round of the core. -> the texts that begin now; the persons' programs show them."""
        if not config.load()["people_page"] or not boardpeople.several(orch_ident.FIRST):
            return []
        from . import store_sums
        found = self.find_told(now)

        def step(had):
            new, told = fresh(had, bounded(had, found, now), now)
            return [(whose(k), text) for k, text in new], told
        return store_sums.tell(step, now)

    def round(self, now=None, post=None):
        """-> the texts posted. What was told is written before the first post: a crash never repeats one."""
        now = time.time() if now is None else now
        if corehome.is_core():
            return self._core(now)
        if not _file().exists() or not config.load()["people_page"] or boardpeople.own() != orch_ident.FIRST or not boardpeople.several(orch_ident.FIRST):
            return []
        d = jobs.read_json(_file(), {})
        had = d.get("told") if isinstance(d, dict) and isinstance(d.get("told"), dict) else {}
        new, told = fresh(had, self.find(now), now)
        if told != had:
            jobs.write_json(_file(), {"told": told})
        if not termnotify.enabled():
            return []
        for _, text in new:
            (post or termnotify.post)(termnotify.osascript, text, "#/people")
        return [text for _, text in new]


def start_loop(every=EVERY):
    """The board's thread for it (daemon). -> an Event: set it to end the loop."""
    done, r = threading.Event(), Round()

    def loop():
        while not done.wait(every):
            r._try("round", r.round)
    threading.Thread(target=loop, name="people-alerts", daemon=True).start()
    return done
