# The core (Rust)

`factoryd` is the core process, `factory-person` the per-person process. Build and test: `README.md`.

## Invariants
- No `unsafe` without a `// SAFETY:` comment that justifies it (clippy `undocumented_unsafe_blocks` is denied).
- No secret in an argument (others can read it) and none in a log or an error message.
- Every write of state goes through the store; no other file or table holds state.
- A crate from outside needs a reason; `Cargo.lock` is committed and builds use `--locked`.
