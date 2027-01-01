"""README.md against the code: every command, option, config key, link and file path it shows is there."""
import argparse
import os
import re

import pytest

from ccbridge import cli_parser, config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPAN = re.compile(r"(?<!`)`((?:[^`\n]|\n(?![ \t]*\n))+)`(?!`)")       # it may run over a line end, not over an empty line
FENCE = re.compile(r"^ *```[^\n]*\n(.*?)^ *```", re.M | re.S)
LINK = re.compile(r"\]\(([^)\s]+)\)")
PATH = re.compile(r"(?:ccbridge|tests|docs|bin|deploy|core|client)/[\w./-]*\w")
CONFIG_SET = re.compile(r"\bccbridge config((?: '?[a-z]\w*=(?:\"[^\"]*\"|[^\s\"])*)+)")       # not `config TASK key=`: those are a run's keys


def _subs(parser):
    return {n: p for a in parser._actions if isinstance(a, argparse._SubParsersAction) for n, p in a.choices.items()}


def _options(parser):
    return {o for a in parser._actions for o in a.option_strings}


def code(text):
    """The commands in code: each line of a block (a `\\` at its end joins the next), each span."""
    for block in FENCE.findall(text):
        yield from block.replace("\\\n", " ").split("\n")
    yield from (re.sub(r"\s*\n\s*", " ", span) for span in SPAN.findall(FENCE.sub("", text)))
    table = re.search(r"^## All commands.*?(?=^## |\Z)", text, re.M | re.S)
    for row in re.findall(r"^\| (`.*?) \| ", table.group() if table else "", re.M):     # here they stand without "ccbridge"
        for span in SPAN.findall(row):
            if re.match(r"[a-z]", span) and not span.startswith("ccbridge"):
                one = re.match(r"([\w -]*?)((?:[\w-]+\\\|)+[\w-]+)(.*)", span)          # `plan start\|add PLAN`: each of them
                every = [f"{one[1]}{w}{one[3]}" for w in one[2].split("\\|")] if one else [span]
                yield from (f"ccbridge {x}".replace("\\|", " ") for x in every)


def _wrong(words, at, path, top):
    """What is not in the parser `at`; `start|add` is each of them."""
    subs = _subs(at)
    if words and subs and re.fullmatch(r"[a-z][\w-]*(?:\|[a-z][\w-]*)*", words[0]):
        return [x for w in words[0].split("|")
                for x in (_wrong(words[1:], subs[w], f"{path} {w}", top) if w in subs else [f"{path} {w}"])]
    known = _options(at) | _options(top)
    return [f"{path} {o}" for w in words for o in re.findall(r"(?:^|(?<=[\[(|]))--[a-z][\w-]*", w) if o not in known]


def wrong_commands(text, parser):
    bad = []
    for line in code(text):
        line = re.sub(r"\s#.*", "", re.sub(r'"[^"]*"|\'[^\']*\'', "TEXT", line))      # a quoted argument and a comment are no command
        for part in re.split(r"\s\|\s+(?!-)|;|&&", line):       # a pipe has blanks around it; `--a|--b` and `--a | --b` are a choice
            words = part.split()
            if "ccbridge" in words:
                words = words[words.index("ccbridge") + 1:]
                words = words[:words.index("--")] if "--" in words else words       # behind it stands another program's command
                bad += _wrong(words, parser, "ccbridge", parser)
    return bad


def wrong_links(text, root=ROOT):
    bad = [t for t in LINK.findall(text) if not re.match(r"\w+:|#", t) and not os.path.exists(os.path.join(root, t.split("#")[0]))]
    heads = {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in re.findall(r"^#+ (.+)$", text, re.M)}
    bad += [t for t in LINK.findall(text) if t.startswith("#") and t[1:] not in heads]
    for span in SPAN.findall(FENCE.sub("", text)):
        if PATH.fullmatch(span) and not os.path.exists(os.path.join(root, span)):
            bad.append(span)
    return bad


def wrong_keys(text):
    """Keys of the section "Configuration" (`- `key`` and the table's first cells) and of `ccbridge config KEY=VALUE`."""
    part = re.search(r"^## Configuration.*?(?=^## |\Z)", text, re.M | re.S)
    named = [k for row in re.findall(r"^(?:- |\| )((?:`\w+`(?:, | / | )*)+)", part.group() if part else "", re.M) for k in re.findall(r"`(\w+)`", row)]
    named += [k for line in code(text) for keys in CONFIG_SET.findall(line) for k in re.findall(r" '?(\w+)=", keys)]
    return [k for k in named if k not in config.DEFAULTS]


@pytest.fixture(scope="module")
def readme():
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def parser():
    return cli_parser.build_parser()


def test_readme_matches_commands_and_options(readme, parser):
    assert wrong_commands(readme, parser) == []


def test_readme_matches_links_and_paths(readme):
    assert wrong_links(readme) == []


def test_readme_matches_config_keys(readme):
    assert wrong_keys(readme) == []


def test_readme_matches_finds_what_is_made_up(parser):
    assert wrong_commands("`ccbridge tsak new`, `ccbridge task nwe`, `ccbridge task new --no-such`, `ccbridge task list`", parser) == [
        "ccbridge tsak", "ccbridge task nwe", "ccbridge task new --no-such"]
    assert wrong_commands("## All commands\n| `plan start\\|strat PLAN` / `tsak new` | does |\n", parser) == ["ccbridge plan strat", "ccbridge tsak"]
    assert wrong_links("[a](docs/none.md) [b](README.md) [c](#nowhere) `tests/no_such.py`") == ["docs/none.md", "#nowhere", "tests/no_such.py"]
    assert wrong_keys("## Configuration\n- `model`, `no_such_key`: x\n\n## Next\n- `other`\n") == ["no_such_key"]
    # the forms the README uses: a span over a line end, a choice of options, KEY=VALUE
    assert wrong_commands("`ccbridge problem add TASK TITLE --rationale TEXT\n  --no-such CMD`", parser) == ["ccbridge problem add --no-such"]
    assert wrong_commands("`ccbridge verify TASK P<n> --accept|--no-such R`, `ccbridge verify TASK (--nor-such R | --reject R)`", parser) == [
        "ccbridge verify --no-such", "ccbridge verify --nor-such"]
    assert wrong_commands("`ccbridge plan start|strat PLAN`, `ccbridge status | grep --no-such`, `ccbridge read -- CMD --no-such`", parser) == ["ccbridge plan strat"]
    assert wrong_keys("`ccbridge config no_such_key=false`, `ccbridge config\n  model=x 'nor_such=[\"a\", 1]'`, `ccbridge config KEY=VALUE`, "
                      "`ccbridge config TASK verify_timeout=9`\n```\nccbridge config not_this=1\n```\n") == ["not_this", "no_such_key", "nor_such"]
