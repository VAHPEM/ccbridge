# -*- coding: utf-8 -*-
"""`ccbridge test` through a broker: output, exit code, limits, one run at a time. A fake docker (testenv_world.py)."""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from broker_world import CLIENT, end, only_linux, w, wait_for  # noqa: E402,F401

from ccbridge import testenv_wire  # noqa: E402

pytestmark = only_linux


def raw(b, data, close=False):
    """What the server answers to these bytes -> [(letter, data)] after H."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(30)
        testenv_wire.at(s.connect, b.sock)
        got = [testenv_wire._frame(s)]
        assert got[0][0] == b"H"
        try:
            s.sendall(data)
        except OSError:
            pass
        if close:
            s.shutdown(socket.SHUT_WR)
        while got[-1][0] is not None:
            got.append(testenv_wire._frame(s))
    return got[1:-1]


def test_broker_ask_output_and_exit_code_of_the_tests(w):  # noqa: F811
    w.flag("rc", "7")
    b = w.broker()
    odd = ["tests/a.py", "-k", "a b", "", "--", "--privileged", "$HOME", "\n", "\u00e4", "\udcff"]
    code, out = w.asked(b, *odd)
    assert code == 7 and out.splitlines() == ["tests say hello"], out
    (call,) = w.calls("run")
    assert call[-len(odd) - 4:] == ["python", "-m", "pytest", "-q", *odd] and "--privileged" not in call[:-len(odd)]
    assert w.asked(b)[0] == 7 and w.calls("run")[1][-5:] == ["python", "-m", "pytest", "-q", "tests"]      # the default
    (w.fake / "rc").unlink()
    assert w.asked(b)[0] == 0 and len(w.calls("build")) == 1
    b.stop()
    assert w.nothing_left()


def test_broker_ask_a_worker_in_a_job(w):  # noqa: F811
    w.flag("rc", "3")
    job = w.ran(f"{CLIENT} -- tests/x.py > $OUT 2>&1; echo code $? >> $OUT")
    assert job.out.splitlines() == ["tests say hello", "code 3"], job.out
    assert w.calls("run")[0][-1] == "tests/x.py" and w.nothing_left()


def test_broker_ask_only_arguments(w):  # noqa: F811
    b = w.broker()
    for before in (["--env-from-tree"], ["--repo", str(w.tmp)]):
        code, out = w.asked(b, before=before)
        assert code == 125 and out.startswith("ccbridge test: refused: ") and len(out.splitlines()) == 1, out
    assert w.calls("run") == []
    assert w.asked(b, before=["--repo", str(w.repo)])[0] == 0
    code, out = w.asked(b, cwd=w.tmp)
    assert code == 0 and out.splitlines()[0] == f"ccbridge test: this tests {w.repo}, not the current folder"


def test_broker_ask_limits_of_a_request(w):  # noqa: F811
    b = w.broker()
    for args in (["x"] * 201, ["x" * 8193], ["ok", "y" * 100000]):
        code, out = w.asked(b, *args)
        assert code == 125 and out == "ccbridge test: refused: at most 200 arguments of at most 8 KB each\n", out
    assert w.calls("run") == []
    assert w.asked(b, *(["z" * 8192] * 200))[0] == 0 and w.calls("run")[0][-200:] == ["z" * 8192] * 200


@pytest.mark.parametrize("data", [b"garbage\n", b"\0" * 100, b"GET / HTTP/1.1\r\n\r\n", b"-1 5\nab\0", b"1 3\nabc", b"2 2\na\0", b"0 1\nx",
                                  b"999999999 999999999\n", b"9" * 5000, b"1 5\nab", b"1", b"[]\n"],
                         ids=range(12))
def test_broker_ask_half_a_request_or_garbage(w, data):  # noqa: F811
    b = w.broker(read=1)
    for close in (True, False):                         # the client has gone quiet, or waits
        got = raw(b, data, close)
        said = b"".join(d for k, d in got if k == b"S")
        assert got[-1] == (b"X", bytes([125])) and said.startswith(b"ccbridge test: refused: "), got
    assert w.calls("run") == [] and w.asked(b)[0] == 0


def test_broker_ask_no_request(w):  # noqa: F811
    b = w.broker(read=1)
    assert raw(b, b"", close=True) == []
    assert raw(b, b"")[-1] == (b"X", bytes([125]))
    idle = [socket.socket(socket.AF_UNIX) for _ in range(5)]
    try:
        for s in idle:
            testenv_wire.at(s.connect, b.sock)
        t0 = time.monotonic()
        assert w.asked(b)[0] == 0 and time.monotonic() - t0 < 30
    finally:
        for s in idle:
            s.close()


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGINT])
def test_broker_ask_a_client_killed_in_the_middle(w, sig):  # noqa: F811
    b = w.broker()
    w.flag("hang")
    p = w.client(b, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                 preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler))
    try:
        wait_for(w.containers)
        p.send_signal(sig)
        assert p.wait(20) == (130 if sig == signal.SIGINT else -9)
        wait_for(lambda: w.containers() == [] and w.snapshots() == [], 20)
    finally:
        end(p)
    (w.fake / "hang").unlink()
    assert w.asked(b)[0] == 0


def test_broker_ask_two_at_once(w):  # noqa: F811
    b = w.broker()
    w.flag("hang")
    first = w.client(b, "one")
    try:
        wait_for(w.containers)
        second = w.client(b, "two")
        try:
            time.sleep(1.5)
            assert len(w.calls("run")) == 1 and second.poll() is None
            (w.fake / "hang").unlink()
            assert first.wait(30) == 0 and second.wait(30) == 0
        finally:
            end(second)
            second.stdout.close()
    finally:
        end(first)
        first.stdout.close()
    assert [c[-1] for c in w.calls("run")] == ["one", "two"]


def test_broker_ask_the_second_waits_only_so_long(w):  # noqa: F811
    b = w.broker(wait=1)
    w.flag("hang")
    first = w.client(b, stdout=subprocess.DEVNULL)
    try:
        wait_for(w.containers)
        code, out = w.asked(b)
        assert code == 125 and out == "ccbridge test: busy: another run of this job has not ended (waited 1 s)\n", out
        assert len(w.containers()) == 1 and first.poll() is None
    finally:
        end(first)


def test_broker_ask_output_of_6_mb(w):  # noqa: F811
    w.flag("big", str(6 * (1 << 20) // 8))
    w.flag("rc", "5")
    whole = b"tests say hello\n" + b"".join(b"%07d\n" % i for i in range(6 * (1 << 20) // 8))
    b = w.broker()
    p = w.client(b)
    out = p.communicate(timeout=100)[0]
    assert p.returncode == 5
    cut = len(whole) - (5 << 20)
    line = b"ccbridge test: %d bytes of the output were cut out here\n" % cut
    assert out == whole[:1 << 20] + (b"" if whole[(1 << 20) - 1:1 << 20] == b"\n" else b"\n") + line + whole[-(4 << 20):]


@pytest.mark.parametrize("size", [0, 5, 10, 11, 49, 50, 51, 52, 500])
@pytest.mark.parametrize("step", [1, 7, 64])
def test_broker_ask_cut_at_every_border(size, step):
    whole, got = bytes(97 + i % 26 for i in range(size)), []
    c = testenv_wire.Cut(got.append, 10, 40)
    for at in range(0, size, step):
        c.add(whole[at:at + step])
    c.end()
    want = whole if size <= 50 else whole[:10] + b"\nccbridge test: %d bytes of the output were cut out here\n" % (size - 50) + whole[-40:]
    assert b"".join(got) == want


def test_broker_ask_while_the_image_is_built(w):  # noqa: F811
    w.flag("build-slow")
    b = w.broker()
    assert w.asked(b)[0] == 0 and len(w.calls("build")) == 1        # it waited


def test_broker_ask_an_image_that_takes_too_long(w):  # noqa: F811
    w.flag("build-hangs")
    b = w.broker(wait=1)
    code, out = w.asked(b)
    assert code == 125 and out == "ccbridge test: the image is still being built (waited 1 s)\n", out


def test_broker_ask_a_build_that_fails(w):  # noqa: F811
    w.flag("build-fails")
    b = w.broker()
    for _ in range(2):
        code, out = w.asked(b)
        assert code == 125 and "step 3 broke" in out.splitlines(), out
        assert out.splitlines()[-1].startswith("ccbridge test: the image could not be built"), out
    assert len(w.calls("build")) == 1 and w.calls("run") == []


def test_broker_ask_docker_down_and_up_again(w):  # noqa: F811
    w.flag("down")
    b = w.broker()
    code, out = w.asked(b)
    assert code == 125 and out.startswith("ccbridge test: docker does not answer") and len(out.splitlines()) == 1, out
    (w.fake / "down").unlink()
    assert w.asked(b)[0] == 0


def test_broker_ask_no_setup_on_main(w):  # noqa: F811
    assert w.asked(w.broker(setup=False)) == (2, "ccbridge test: no setup there\n")


def test_broker_ask_never_0_without_the_tests_own(w):  # noqa: F811
    """The server killed in the middle, a socket nobody serves, no socket at all."""
    b = w.broker()
    w.flag("hang")
    p = w.client(b)
    try:
        wait_for(w.containers)
        os.kill(b.p.pid, signal.SIGKILL)
        out = p.communicate(timeout=30)[0].decode()
    finally:
        end(p)
    assert p.returncode == 125 and out.splitlines()[-1] == "ccbridge test: the broker went away before the tests ended", out
    wait_for(lambda: w.containers() == [] and w.snapshots() == [])
    for sock in (b.sock, str(w.tmp / "none")):
        code, out = w.asked(sock)
        assert code == 125 and out.startswith("ccbridge test: no broker answers") and len(out.splitlines()) == 1, out


def test_broker_ask_a_closed_stdout_keeps_the_exit_code(w):  # noqa: F811
    w.flag("rc", "4")
    r, wr = os.pipe()
    os.close(r)
    p = w.client(w.broker(), stdout=wr, stderr=wr)
    os.close(wr)
    assert p.wait(30) == 4
