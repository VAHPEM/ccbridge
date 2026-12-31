# -*- coding: utf-8 -*-
"""Where a job finds plain `cargo` (a verify command calls it) when the PATH it got has none; `core/README.md`.

Added at the END of PATH: the real `stable` toolchain's `bin`, then rustup's `~/.cargo/bin`. The order matters: in a box rustup's
proxies have no settings file and so no default toolchain, and cargo looks for a subcommand (`cargo clippy`) in `~/.cargo/bin` BEFORE
PATH unless that folder is already on PATH. Standard library only."""
import glob
import os
import shutil


def add(env):
    """`env` with those folders appended to its PATH; unchanged when it finds a `cargo` already or there is no such toolchain."""
    path, home = env.get("PATH"), env.get("HOME") or os.path.expanduser("~")
    if not path or shutil.which("cargo", path=path):
        return env
    rustup = env.get("RUSTUP_HOME") or os.path.join(home, ".rustup")
    found = sorted(glob.glob(os.path.join(glob.escape(rustup), "toolchains", "stable-*", "bin")))
    if found:
        proxies = os.path.join(env.get("CARGO_HOME") or os.path.join(home, ".cargo"), "bin")
        env["PATH"] = os.pathsep.join([path, found[0], proxies])
    return env
