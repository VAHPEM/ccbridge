# Outgoing scan

Shows what `git push` would send from a repository and scans exactly that, before the push. It does not push.

```sh
python3 deploy/scan/outgoing.py --install                      # once: the pinned Betterleaks, into ~/.local/share/outgoing-scan
python3 deploy/scan/outgoing.py --names FILE REPOSITORY...     # before each push
```

| exit code | meaning |
|---|---|
| 0 | clean, or nothing to send |
| 1 | findings |
| 2 | could not scan: Betterleaks missing, wrong checksum or stopped early, fetch failed, no upstream, content in Git LFS, a git setting that sends more (below), ... Never read it as clean |

## What it looks at

It fetches, then takes what the current branch has beyond its upstream: every commit's header and message, the lines each
commit adds (also in files git calls binary), each merge against its parents and against the point where it left the
upstream, the upstream against HEAD, the names of new files, and the branch's name when the upstream's is another.

It knows one kind of push: the current branch, to the address its upstream was fetched from. It refuses (exit 2) where a
plain `git push` would do something else: `remote.<name>.pushurl`, `.push` or `.mirror`, several addresses,
`pushInsteadOf`, another push remote, `push.default=matching`, `push.followTags`, and submodules pushed along
(`push.recurseSubmodules`, `submodule.recurse`). It also refuses when the upstream branch is gone at the remote.

- **Secrets:** [Betterleaks](https://github.com/betterleaks/betterleaks) (MIT) with its own rules, plus one pattern for ntfy topics.
- **Private data:** home folders, tailnet names, private IPv4 addresses, and this machine's host name (asked from the
  system). Other names (people, machines) come from the file given with `--names` or `$OUTGOING_SCAN_NAMES`: one name per
  line, or `re:` and a regular expression. Keep that file outside every repository.
- **Files:** new files whose name looks like a key, a database, a credentials file or `.env`.

A finding is printed as rule, commit, file, line and fingerprint, never with its value. A subject, file name or branch
name that holds a found value is withheld as a whole, also when the value was found in another
repository of the same call.

## Known false finds

Add `<fingerprint> <reason>` to `allow.txt` here, or to a file of your own given with `--allow`. An entry holds for one rule,
one file and one value (of a key pair: both halves). `betterleaks:allow` marks in the text have no effect.

## No found value leaves the machine

Betterleaks can ask a service whether a secret works. Its `docs/scanning.md` ("Provider modes", v2.0.3) says this is off
unless `--validate`, `--analyze` or their environment variables turn it on, and that a flag wins over the variable. The
script passes `--validate=false --analyze=false` and an environment without any inherited variable. A test runs the real
program against a local port and sees no connection.

## The pinned version

`betterleaks.json` holds the version and the checksums of the archive and of the program inside; the program's is compared
on every run, right before it starts. A tools folder that others can write to is refused. For a new version: take the archives' checksums from the release's `checksums.txt`, compute the programs',
read the release notes for changed flags, then run `tests/test_outgoing_scan.py`.

## Limits

Tags are not scanned: `git push --tags`, another branch or another remote on the command line is another push. Archives and pictures are read as raw bytes, not unpacked. Betterleaks sees text without file names,
so its few rules for one kind of file only (such as `.tf` or `nuget.config`) do not apply.
