# `download_file`: copy a file from a lab host to this machine

labhand can put a local file on a lab host with `upload_file`, but cannot fetch one back. Add the mirror as a library call, `shell.download_file`, and as an MCP tool of the same name.

Files can be multi-GB memory dumps or malware samples. The copy is therefore streamed with bounded memory, appears under its final name only when complete, never lands in a git checkout, and is never executed.

Must hold:
- `shell.download_file(path, dest=None, host=None, overwrite=False, max_bytes=None, timeout=600)` returns a `VMResult`; refusals and failures are `ok=False` with the reason in `summary`. An unknown host gives the usual `hosts.check` message for `download_file`.
- Remote path: relative means inside `samples/`, absolute is used as is. On Windows hosts backslashes become `/`, and `C:\x` becomes `/C:/x`.
- `shell.download_dir(host)`: `$LABHAND_DOWNLOAD_DIR/<host>`, else `~/labhand-downloads/<host>` (expanded). It is the default destination. `dest` is a file path, or a folder if it exists as one or ends in `/`. Missing folders are created, before the remote file is examined, so they exist even if the copy is then refused.
- Success: file mode 0600; `known` includes exactly `size <n> bytes` and `sha256 <hex>` as entries.
- The temporary file sits beside the target, its name ends in `.part`, and it is gone after any outcome.
- SFTP work goes through `remote._sftp_op(host, fn)` and uses only these calls: `stat(path)`, `get_channel().settimeout(...)`, `open(path, "rb")` as a context manager, and data only through paramiko's `readv([(offset, length), ...])`. Each `readv` call covers one 8 MiB window (the last may be shorter).
- An existing target is kept unless `overwrite=True`: `already exists`, and the remote file is not opened.
- `max_bytes` (default 32 GiB) is checked before the remote file is opened: `over the <max_bytes>-byte cap`.
- Free space is checked with `shutil.disk_usage(...).free` (`shutil` imported in `shell`): `only <free> bytes are free`.
- Missing remote file: `<path> does not exist on <host>`. Remote directory: `is a directory`. Fewer bytes than the initial size: `changed while it was copied`.
- `timeout` bounds the whole transfer, measured with `remote._time.monotonic()`: `timed out after <timeout>s`. A silent channel (`socket.timeout`) is cut off after at most 60 s: `stalled`. Both drop the pooled connection exactly once with `remote._drop(host)`.
- `shell._git_checkout_of(path)` returns the git work tree containing the path (or its nearest existing parent), else `None`. A target inside one, also through a symlink, is refused with `inside the git checkout`, and nothing is created.
- MCP tool `download_file`: same parameters, a title and all four hints: not read-only, destructive, idempotent, closed-world.
- The README and the project's tool tables list it.
