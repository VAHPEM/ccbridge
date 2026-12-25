"""Seconds of an answer: one alone, four at once, and with the other helper busy at the same time.

  python3 speed.py READER_DOOR WATCHER_DOOR     ('small big', or 'big big' for one model in both roles)

Uses open cases only (61 outputs, 8 jobs), an output never twice: the server's cache would flatter the second time."""
import concurrent.futures
import sys
import threading
import time

import common
import reader
import watcher


def spread(secs):
    secs = sorted(secs)
    return "median %.1f, 90 %% %.1f, longest %.1f (%d answers)" % (secs[len(secs) // 2], secs[int(len(secs) * .9)], secs[-1], len(secs))


def read(door, some, at_once):
    with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        got = list(pool.map(lambda x: reader.answer(x[3], x[2], door, None, "", 60)[1], some))
    return [r["secs"] for r in got], sum(bool(r.get("away")) for r in got)


def look(door, job, share=1.0):
    """One look at a job, at this share of its length -> seconds."""
    task, steps = watcher.load(job)
    t = int((job["end"] - job["start"]) * share)
    user = watcher.question(job, task, steps, t)[1]
    return common.ask(door, [{"role": "system", "content": watcher.SYSTEM}, {"role": "user", "content": user}], watcher.SCHEMA, 500, 180)[1]


def main():
    small, big = sys.argv[1:3]
    outputs = [x for x in reader.tasks("open") if x[2] == reader.FAILED]
    parts = outputs[1::6], [x for i, x in enumerate(outputs) if i % 6 in (2, 3)], [x for i, x in enumerate(outputs) if i % 6 in (4, 5)]
    jobs = watcher.jobs(False, "real")[::9][:8]
    read(small, outputs[:1], 1)                                         # the first question after a start is not counted
    for name, at_once, part in (("alone", 1, parts[0]), ("four at once", 4, parts[1])):
        secs, away = read(small, part, at_once)
        print("reader, %s: %s, no answer %d" % (name, spread(secs), away))
    print("watcher, alone, new job: %s" % spread([look(big, j, .8) for j in jobs]))
    print("watcher, alone, same job later: %s" % spread([look(big, j, .85) for j in jobs[-1:]]))
    stop, seen = threading.Event(), []

    def keep():
        while not stop.is_set():
            for j in jobs:
                if not stop.is_set():
                    seen.append(look(big, j, .5 + .05 * (len(seen) % 9)))
    t = threading.Thread(target=keep)
    t.start()
    time.sleep(1)
    secs, away = read(small, parts[2], 4)
    stop.set()
    t.join()
    print("reader, four at once, watcher busy: %s, no answer %d" % (spread(secs), away))
    print("watcher, reader busy: %s" % spread(seen))


if __name__ == "__main__":
    sys.exit(main())
