# Two labhand processes overwrite each other's saved output files

When a tool's output is longer than one page, labhand saves the full text to a file in the work directory on the host and tells the reader which file to page through, for example `full output -> samples/_ghidra_001.txt`. The number in that name starts again at 001 in every Python process.

So two labhand processes working against the same host (two MCP servers, two library scripts, or simply one run after another) both write `_ghidra_001.txt`. One silently overwrites the other's output, and whoever reads the file back later gets the wrong data, with no error or warning.

Wanted: every call that saves output gets its own file name, whichever process or thread makes it and whenever it happens. The name must also be safe whatever label (the `stem` argument) the caller passes, because it is used as a file name in the work directory.

Must hold:
- `output._spill(host, text, stem="out")` in `labhand/output.py` keeps its signature and its return value `(inline_text, saved_path_or_None)`. It still saves through the module's `_save_to_host(host, name, data)`, where `name` is the bare file name. The naming stays inside this module.
- Two separate processes that each save once with the same stem get different names.
- Names contain the process id (as given by `os.getpid()`) in decimal.
- Names still differ when the process id and the clock (`time.time_ns()`) are both the same, for example after a process id is reused or with a clock that stands still.
- Many calls in one process within the same nanosecond, and many threads in several processes saving at the same moment, all get different names.
- A name starts with `_`, then the stem, then `_`, and ends with `.txt`. Stems that are already safe stay recognisable: `cmd_out` gives a name starting with `_cmd_out_`, `job_a.b-c` one starting with `_job_a.b-c_`.
- For any stem (with slashes, spaces, `..`, non-ASCII letters, shell characters, empty, or 300 characters long) the name is one path component made only of ASCII letters, digits, `.`, `_` and `-`. It never contains `..` and is at most 120 characters long.
- When the inline text is shortened to head and tail, its hint still names exactly the saved file: `read_file(path="<name>", host="<host>")`. The returned path is the one `_save_to_host` returned.
- Text of at most one page is still returned whole and not saved.
