# -*- coding: utf-8 -*-
"""What is left in `ccbridge/orchestrator_rules/roles/` (the six answer templates, the credits) and docs/ROLES.md. The rules of
each role are in `src/` and pinned in test_rule_texts.py.

Pinned: the files, the exact template headings (the machine check of an answer looks for them), no forbidden phrase in any
rule text. Pure file reads, hermetic."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ROLES_DIR = ROOT / "ccbridge" / "orchestrator_rules" / "roles"
ROLES = ("orchestrator", "app", "builder", "small", "reviewer", "eureka", "reader")
EXTRA = {"landscape": "## Options", "constraints": "## Limits", "component": "## Comparison",
         "build-pack": "## Use it", "numbers": "## Numbers", "known-issue": "## Status"}
COMMON = ["## Answer", "## Findings", "## Not found", "## Proposals"]
FORBIDDEN = ("bypasspermissions", "skip the test", "skip the check", "skip the review", "skip verification",
             "no need to test", "--no-verify")


def read(name):
    return (ROLES_DIR / name).read_text(encoding="utf-8")


def flat(text):
    return " ".join(text.split())


def headings(text):
    return [line for line in text.splitlines() if re.match(r"#{1,6} ", line)]


def test_the_folder_holds_exactly_the_known_files():
    assert {p.name for p in ROLES_DIR.glob("*.md")} == {"SOURCES.md"}
    assert {p.name for p in (ROLES_DIR / "templates").iterdir()} == {k + ".md" for k in EXTRA}


@pytest.mark.parametrize("kind", sorted(EXTRA))
def test_template_headings_exact(kind):
    text = read("templates/%s.md" % kind)
    heads = headings(text)
    assert heads[0] == "## Answer" and text.startswith("## Answer\n")
    assert [h for h in heads if h != EXTRA[kind]] == COMMON
    assert heads.count(EXTRA[kind]) == 1
    findings = text.split("## Findings\n", 1)[1].split("\n## ", 1)[0].strip()
    assert findings.startswith("- [VERIFIED|CITED|ASSUMED] ") and findings.endswith("<url>")


def test_component_template_has_the_pick_it_if_column():
    assert "| pick it if |" in read("templates/component.md")


def test_one_eureka_guard_roles_doc_lists_the_wall():
    doc = flat((ROOT / "docs" / "ROLES.md").read_text(encoding="utf-8"))
    assert ("web search and web fetch only, no repository, no key, no command, no file, public terms in the question, and an "
            "answer framed as untrusted data") in doc


def test_one_eureka_no_rule_names_the_old_command():
    rules = ROLES_DIR.parent
    for p in rules.rglob("*.md"):
        t = p.read_text(encoding="utf-8")
        assert "ccbridge research" not in t, p.name


def test_no_forbidden_phrase():
    for p in ROLES_DIR.parent.rglob("*.md"):
        t = flat(p.read_text(encoding="utf-8")).lower()
        t = t.replace("never set an api key or `--permission-mode bypasspermissions`", "")      # the ban itself
        assert [w for w in FORBIDDEN if w in t] == [], p.name


def test_sources_and_roles_doc():
    sources = read("SOURCES.md")
    assert len(re.findall(r"^\| [\w-]+/[\w-]+", sources, re.M)) == 13
    assert "trailofbits/skills" in sources and "CC BY-SA 4.0 (ideas only)" in sources
    doc = (ROOT / "docs" / "ROLES.md").read_text(encoding="utf-8")
    for role in ROLES:
        assert re.search(r"^\| %s \| " % role, doc, re.M), role
    for kind in EXTRA:
        assert "`%s`" % kind in doc, kind
