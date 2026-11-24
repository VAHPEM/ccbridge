# -*- coding: utf-8 -*-
"""The check of a --mast policy copy (pol-rev3 F8): the copy ccbridge derives (`mast.derive_policy`) must parse,
set the [audit] / [taint] paths, and differ from the policy in nothing else. Checked with tomllib in this Python
(3.11+), else in the mast CLI's own Python (its `#!` line); refused when neither has tomllib, never skipped."""
import json
import os
import sys


class MastError(Exception):
    """A --mast wiring that cannot be made safely (no policy, no binary, a foreign `mast` server, bad JSON)."""


_CHECK = r"""
import json, sys
try:
    import tomllib
except ImportError:
    print(json.dumps({"error": "no tomllib"})); sys.exit(0)
text, derived, paths = (json.loads(open(f, encoding="utf-8").read()) for f in sys.argv[1:4])
try:
    src, new = tomllib.loads(text), tomllib.loads(derived)
except tomllib.TOMLDecodeError as e:
    print(json.dumps({"error": f"policy is not valid TOML: {e}"})); sys.exit(0)
for name, value in paths.items():
    if not isinstance(new.get(name), dict) or new[name].get("path") != value:
        print(json.dumps({"error": f"policy copy: [{name}] path did not take effect"})); sys.exit(0)
    new[name] = {k: v for k, v in new[name].items() if k != "path"}
    src[name] = {k: v for k, v in (src.get(name) or {}).items() if k != "path"}
if {k: v for k, v in src.items() if v != {}} != {k: v for k, v in new.items() if v != {}}:
    print(json.dumps({"error": "policy copy differs from the policy in more than [audit] / [taint] path"}))
else:
    print(json.dumps({"ok": True}))
"""


def _interpreters(binary):
    """Pythons that may have tomllib: this one, then the mast CLI's own (its `#!` line)."""
    out = [sys.executable]
    try:
        with open(binary or "", "rb") as fh:
            first = fh.readline(300).decode("utf-8", "replace")
        if first.startswith("#!") and "python" in first:
            out.append(first[2:].strip().split()[0])
    except OSError:
        pass
    return out


def _checked(text, derived, paths, binary=None):
    """The copy parses, sets our paths, and differs from the source in nothing else: checked with tomllib, in
    this Python (3.11+) or else in the mast CLI's Python; refused when neither has tomllib (never skipped)."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="ccbridge-policy-") as tmp:
        files = []
        for i, v in enumerate((text, derived, paths)):
            files.append(os.path.join(tmp, f"{i}.json"))
            with open(files[-1], "w", encoding="utf-8") as fh:
                json.dump(v, fh)
        last = "no Python with tomllib"
        for py in _interpreters(binary):
            try:
                p = subprocess.run([py, "-I", "-c", _CHECK] + files, capture_output=True, text=True, timeout=60,
                                   stdin=subprocess.DEVNULL)
                doc = json.loads(p.stdout.strip().splitlines()[-1])
            except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
                last = f"{py}: {type(e).__name__}"
                continue
            if doc.get("ok"):
                return
            if doc.get("error") != "no tomllib":
                raise MastError(doc["error"])
            last = f"{py} has no tomllib"
    raise MastError(f"cannot check the policy copy ({last}): needs Python 3.11+ here or in the mast CLI")
