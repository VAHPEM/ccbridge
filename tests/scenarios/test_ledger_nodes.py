# -*- coding: utf-8 -*-
"""Nodes and evidence (docs/core/spec/ledger.md, "Writing", "Nodes and evidence"), by the acts on a plan's ledger."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


@checks("LEDG-3")
def test_a_node_is_started_once_and_the_refusal_names_its_state():
    with world.World() as w:
        p = w.plan("Alpha")
        n = w.cc("plan", "add", p, "P1", "the first idea").out.split()[1]
        w.cc("plan", "start", p, n)
        for _ in range(2):
            assert f"{n} is in_progress, not todo" in w.cc("plan", "start", p, n, code=2).err


@checks("LEDG-3")
def test_of_many_starts_at_once_one_takes_effect():
    with world.World() as w:
        p = w.plan("Alpha")
        n = w.cc("plan", "add", p, "P1", "the first idea").out.split()[1]
        codes = [r.result().code for r in [w.begin("plan", "start", p, n) for _ in range(8)]]
        assert sorted(codes) == [0] + [2] * 7, codes


@checks("LEDG-13")
def test_a_dead_end_needs_what_it_rests_on():
    with world.World() as w:
        p = w.plan("Alpha")
        n = w.cc("plan", "add", p, "P1", "the first idea").out.split()[1]
        w.cc("plan", "start", p, n)
        assert "assumption" in w.cc("plan", "close", p, n, "dead_end", "--reason", "it did not work", code=2).err
        assert "in_progress" in w.cc("plan", "start", p, n, code=2).err, "the refused end changed the node"
        w.cc("plan", "close", p, n, "dead_end", "--reason", "it did not work", "--assumption", "the door is made of wood")


@checks("LEDG-5")
def test_what_is_written_at_once_is_all_there_with_ids_of_its_own():
    with world.World() as w:
        p = w.plan("Alpha")
        for words in (["plan", "add", p, "P1", "idea number {}"], ["plan", "evidence", p, "P1", "seen number {}", "--content", "text {}"]):
            said = [r.result() for r in [w.begin(*[x.format(n) for x in words]) for n in range(12)]]
            assert [r.code for r in said] == [0] * 12, [r.err for r in said]
            ids = {r.out.split(" on ")[0] for r in said}
            assert len(ids) == 12, f"an id was given twice: {sorted(ids)}"


@differs("LEDG-17", "ledger", "2 MiB of evidence were taken")
def test_evidence_that_is_too_large_is_refused():
    with world.World() as w:
        p = w.plan("Alpha")
        w.write(world.REPO + "/big.txt", "x" * (2 << 20))
        r = w.cc("plan", "evidence", p, "P1", "a long text", "--content-file", world.REPO + "/big.txt", code=None)
        assert r.code == 2, "2 MiB of evidence were taken"
        assert "hash" in r.err, r.err
