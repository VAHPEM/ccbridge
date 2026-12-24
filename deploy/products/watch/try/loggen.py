"""Writes made-up log lines, half plain Vietnamese text, half JSON. Every line carries the pod name and a running number.

RATE lines a second. Line 100 and every 1000th after it holds a fixed phrase to search for: once with accents,
once without, once with the accents typed as separate marks (NFD). The last line, on SIGTERM, says how many were written.
"""
import json
import os
import signal
import sys
import time
import unicodedata

POD, RATE = os.environ.get("HOSTNAME", "pod"), float(os.environ.get("RATE", "10"))
TEXTS = ["Khách hỏi về thời gian giao hàng ở Đà Nẵng", "Đã trả lời câu hỏi, dùng 3 đoạn tài liệu",
         "Không tìm thấy tài liệu phù hợp, hỏi lại người dùng", "Gọi mô hình xong, câu trả lời dài 212 từ"]
ACCENTS, PLAIN = "Đơn hàng đã hủy theo yêu cầu", "Don hang da huy theo yeu cau"
stop = []


def text(n):
    if n % 1000 == 100:
        return "%s KIM-%s-%d" % (ACCENTS, POD, n)
    if n % 1000 == 101:
        return "%s KIM-%s-%d" % (PLAIN, POD, n)
    if n % 1000 == 102:
        return unicodedata.normalize("NFD", "%s KIM-%s-%d" % (ACCENTS, POD, n))
    return TEXTS[n % 4]


def line(n):
    t = text(n)
    if n % 2:
        return "%s INFO [%s #%d] %s (%d ms)" % (time.strftime("%H:%M:%S"), POD, n, t, n * 7 % 900)
    return json.dumps({"level": "error" if n % 50 == 0 else "info", "msg": t, "pod_self": POD, "n": n,
                       "ms": n * 7 % 900, "trace_id": "%032x" % (n * 7919)}, ensure_ascii=False)


def main():
    signal.signal(signal.SIGTERM, lambda *a: stop.append(1))
    n, start = 0, time.monotonic()
    while not stop:
        due = int((time.monotonic() - start) * RATE)
        while n < due:
            n += 1
            sys.stdout.write(line(n) + "\n")
        sys.stdout.flush()
        time.sleep(0.1)
    print("HET pod=%s total=%d" % (POD, n + 1), flush=True)
    time.sleep(2)   # so that `load.sh kill-one` still reads that line


if __name__ == "__main__":
    main()
