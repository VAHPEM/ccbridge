"""A fixed piece of work, to tell how slow the machine's processor is beside the host's."""
import time


def seconds():
    t, x = time.perf_counter(), 0
    for i in range(3_000_000):
        x = (x * 31 + i) % 1000003
    return round(time.perf_counter() - t, 3)
