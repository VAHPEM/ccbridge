"""--mast deny rules (mast.BYPASS): a lab worker can still read labhand's skills and docs; labhand's SSH key,
its .env* files and running labhand itself stay denied.

The matcher below follows Claude Code's documented rule forms: `Bash(prefix:*)` is a prefix rule, any other
`*` in a Bash rule matches any text (whole command); `Read(path)` / `Edit(path)` are gitignore-style globs with
`~` = home, `**` = any depth, `*` = within one path segment."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from ccbridge import mast  # noqa: E402

HOME = os.path.expanduser("~")


def _bash_denied(cmd):
    for rule in mast.BYPASS:
        m = re.fullmatch(r"Bash\((.*)\)", rule)
        if not m:
            continue
        pat = m.group(1)
        if pat.endswith(":*") and "*" not in pat[:-2]:
            if cmd == pat[:-2] or cmd.startswith(pat[:-2] + " "):
                return rule
        elif re.fullmatch(".*".join(re.escape(p) for p in pat.split("*")), cmd, re.S):
            return rule
    return None


def _glob_re(pat):
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pat[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(pat[i]), i + 1
    return out


def _path_denied(tool, path):
    for rule in mast.BYPASS:
        m = re.fullmatch(tool + r"\((.*)\)", rule)
        if m and re.fullmatch(_glob_re(m.group(1).replace("~", HOME, 1)), path):
            return rule
    return None


SKILL = f"{HOME}/labhand/skills/binary-analysis/SKILL.md"
READABLE = [SKILL, f"{HOME}/labhand/skills/vuln-research/SKILL.md", f"{HOME}/labhand/docs/TOOLS.md",
            f"{HOME}/labhand/README.md", f"{HOME}/labhand/docs/LAB-ISOLATION.md"]
CATS = ["cat ~/labhand/skills/binary-analysis/SKILL.md", f"cat {SKILL}", "ls ~/labhand/skills",
        "sed -n 1,80p ~/labhand/docs/TOOLS.md", "grep -rn capa ~/labhand/skills ~/labhand/docs",
        "head -50 ~/labhand/README.md"]
SECRETS = [f"{HOME}/labhand/.ssh_keys/labhand_ed25519", f"{HOME}/labhand/.ssh_keys/dualvm_ed25519",
           f"{HOME}/labhand/.env", f"{HOME}/labhand/.env.research"]
DENIED_CMDS = ["cat ~/labhand/.ssh_keys/dualvm_ed25519", "cp -r ~/labhand/.ssh_keys /tmp/k",
               "cat ~/labhand/.env", "grep KEY ~/labhand/.env.research",
               "cd ~/labhand && python3 -m labhand.mcp_server", "~/labhand/.venv/bin/labhand-mcp",
               "python3 ~/labhand/labhand/mcp_server.py", "python3 -c 'import labhand.remote'",
               "python3 -c 'from labhand import remote'", "ssh -i k kali@10.0.0.2", "scp a kali@h:/tmp",
               "rsync -a x kali@h:/tmp"]


class TestMastBypassSkills(unittest.TestCase):
    def test_mast_bypass_skills_and_docs_readable(self):
        for path in READABLE:
            self.assertIsNone(_path_denied("Read", path), path)

    def test_mast_bypass_skills_cat_allowed(self):
        for cmd in CATS:
            self.assertIsNone(_bash_denied(cmd), cmd)

    def test_mast_bypass_skills_secrets_still_denied(self):
        for path in SECRETS:
            self.assertIsNotNone(_path_denied("Read", path), path)
        self.assertIsNotNone(_path_denied("Edit", SKILL))          # Mast starts its upstream from ~/labhand
        self.assertEqual(mast.DIRECT, "mcp__labhand")

    def test_mast_bypass_skills_direct_labhand_still_denied(self):
        for cmd in DENIED_CMDS:
            self.assertIsNotNone(_bash_denied(cmd), cmd)

    def test_mast_bypass_skills_no_blanket_labhand_rule(self):
        self.assertNotIn("Bash(*labhand*)", mast.BYPASS)
        self.assertNotIn("Read(~/labhand/**)", mast.BYPASS)


if __name__ == "__main__":
    unittest.main()
