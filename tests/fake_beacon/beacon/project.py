"""Fake beacon.project for ccbridge's tests: setup adds .mcp.json + a CLAUDE.md block (backup of an
existing CLAUDE.md, like the real one); teardown removes them and leaves a new backup behind."""
import os

BLOCK = "\n<!-- beacon worker rules -->\nrules\n<!-- /beacon -->\n"


def setup_project(project):
    claude = os.path.join(project, "CLAUDE.md")
    if os.path.exists(claude):
        with open(claude) as fh, open(claude + ".beacon-bak", "w") as bak:
            bak.write(fh.read())
    with open(claude, "a") as fh:
        fh.write(BLOCK)
    with open(os.path.join(project, ".mcp.json"), "w") as fh:
        fh.write('{"mcpServers": {"beacon": {}}}')
    return ["CLAUDE.md: added worker rules", ".mcp.json: added beacon MCP server"]


def teardown_project(project, dry_run=False):
    out = []
    mcp = os.path.join(project, ".mcp.json")
    if os.path.exists(mcp):
        with open(mcp) as fh, open(mcp + ".beacon-bak", "w") as bak:
            bak.write(fh.read())
        os.remove(mcp)
        out.append(".mcp.json: removed")
    claude = os.path.join(project, "CLAUDE.md")
    if os.path.exists(claude):
        with open(claude) as fh:
            text = fh.read().replace(BLOCK, "")
        if text.strip():
            with open(claude, "w") as fh:
                fh.write(text)
        else:
            os.remove(claude)
        out.append("CLAUDE.md: removed worker rules")
    return out
