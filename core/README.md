# core

A Cargo workspace with two programs, `factoryd` and `factory-person`. Each prints its name and version and exits.

## Build and test

    cargo test --locked --offline --manifest-path core/Cargo.toml
    cargo clippy --locked --offline --manifest-path core/Cargo.toml --all-targets -- -D warnings

Build output goes to `core/target/` (ignored by git). The client in `client/` is a separate Cargo project.

## Toolchain

rustup's `stable` toolchain (1.101 or newer, with clippy and rustfmt), installed in the user's home. `rust-toolchain.toml`
names it. Updating `stable` on the machine updates what jobs and the suite use.

- **In a box** (jobs, verify commands, the merge suite) the toolchain is read-only: config `box_tools` names
  `~/.rustup/toolchains` and `~/.cargo/bin`, nothing else of either folder. rustup's `cargo` in `~/.cargo/bin` does not
  start there (no settings file, so no default), except from inside `core/`.
- **Jobs and verify commands** find plain `cargo`: when PATH has none, ccbridge adds the `stable` toolchain's `bin` folder
  to its end (`ccbridge/rustpath.py`).
- **`tests/run_suite.sh`** takes `cargo` from the toolchain named here, else from PATH, and fails when there is none.

## Dependencies

There are none yet, so nothing is fetched and everything builds without network. The box's home is thrown away, so a
downloaded crate does not survive a job. When the first crate is added: it is fetched once outside the box
(`cargo fetch --locked --manifest-path core/Cargo.toml`, with `CARGO_HOME` set to a folder of its own that holds no
credentials), config `box_tools` shows that folder read-only, and the box's `CARGO_HOME` points to it. This step is not
built or tested yet.
