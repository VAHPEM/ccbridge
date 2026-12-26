"""Fake beacon.project for ccbridge's tests: setup adds .mcp.json + a CLAUDE.md block (backup of an
existing CLAUDE.md, like the real one); teardown removes them and, like an old beacon, leaves the CLAUDE.md
backup behind (byte for byte the restored file). FAKE_TEARDOWN_BAK makes it leave what the new beacon keeps:
`differ` (Ve edited CLAUDE.md during the run: the backup differs), `missing` (CLAUDE.md is gone, its backup
stays), `old` (a CLAUDE.md.beacon-bak.old from an older run, moved aside by setup)."""
import os

BLOCK = "\n<!-- beacon worker rules -->\nrules\n<!-- /beacon -->\n"


def setup_project(project, allow_labhand=False, allow_mac=False):
    """--allow-labhand / --allow-mac add the `labhand` / `labhand-mac` server, like the real one."""
    claude = os.path.join(project, "CLAUDE.md")
    if os.path.exists(claude):
        with open(claude) as fh, open(claude + ".beacon-bak", "w") as bak:
            bak.write(fh.read())
    with open(claude, "a") as fh:
        fh.write(BLOCK)
    servers = ['"beacon": {}'] + (['"labhand": {}'] if allow_labhand else []) + (['"labhand-mac": {}'] if allow_mac else [])
    if os.environ.get("FAKE_SETUP_KEEP_MAC") and not allow_mac:    # a setup that keeps a labhand-mac it found
        try:
            with open(os.path.join(project, ".mcp.json")) as fh:
                if '"labhand-mac"' in fh.read():
                    servers.append('"labhand-mac": {}')
        except OSError:
            pass
    with open(os.path.join(project, ".mcp.json"), "w") as fh:
        fh.write('{"mcpServers": {' + ", ".join(servers) + '}}')
    if os.environ.get("FAKE_TEARDOWN_BAK") == "old":
        with open(claude + ".beacon-bak.old", "w") as fh:
            fh.write("an older run's copy of Ve's CLAUDE.md\n")
    return (["CLAUDE.md: added worker rules", ".mcp.json: added beacon MCP server"]
            + ([".mcp.json: added labhand-mac MCP server (--allow-mac)"] if allow_mac else []))


def teardown_project(project, dry_run=False):
    if os.environ.get("FAKE_BEACON_TEARDOWN_FAIL"):
        raise SystemExit("teardown broke")
    out = []
    mcp = os.path.join(project, ".mcp.json")
    if os.path.exists(mcp):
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
    mode = os.environ.get("FAKE_TEARDOWN_BAK")
    if mode == "differ" and os.path.exists(claude):
        with open(claude, "a") as fh:
            fh.write("Ve's edit during the run\n")
    elif mode == "missing" and os.path.exists(claude):
        os.remove(claude)
    return out
