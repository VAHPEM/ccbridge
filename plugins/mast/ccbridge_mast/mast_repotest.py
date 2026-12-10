# -*- coding: utf-8 -*-
"""The Mast gate plugin of `task new --repo-test HOSTS` (design G-9b T35, Ve's answers of 7 Dec 2026).

Mast loads it from the copy `<run>/mast/plugin/ccb_repotest.py` (`[gate] plugin = "ccb_repotest:RepoTestGate"`, the
rest of `[gate]` its options; `mast/mast/gateway/gate.py:load_gate`) and asks `check(ctx)` before EVERY forwarded
call. Standard library only; `mast.gateway.gate` is imported inside `check`, so ccbridge's tests pass a fake one.

Options: `hosts` (the task's lab hosts), `commits` (allowed commits: the task's base and the ones the orchestrator
named), `base` (the task's base commit), `worktree`, `task`, `vm_dir` (`ccb-<task id>`), `downloads` (the folder a
`download_file` may write into, default ~/labhand-downloads), `stage` (<CCBRIDGE_HOME>/mast-stage/<task>/stage:
staged upload copies; outside the run folder, which beacon's hook keeps every MCP call from naming),
`git_dir` (the repository's common git dir, recorded at task creation: the gate's git never reads the worktree).

1. a tripwire fired or the tool is not pinned -> deny; 2. another upstream -> Mast's default gate;
3. labhand: a call without `host`, or with a host outside `hosts` -> deny; then by tool:
   vm_status, job_poll, read_file: allow · run_cmd, run_script, job_start: allow (any text) ·
   vm_start: allow unless `disposable` · download_file: allow with an integer `max_bytes` when `dest` is absent or an
   absolute path inside `downloads`, its host, remote path, local path and size cap in the facts (the size on the Mac
   in the next call's `downloaded` facts) · upload_file, two steps (stage-then-upload): a
   `git archive --format=tar <commit>` tar under `<worktree>/tmp/repo-test/`, named `<vm_dir>/<file>`, where <commit>
   is allowed or a snapshot commit (its only parent is `base`), checked by content (sha256 of the gate's own
   `git archive` of it, its git isolated from the worktree) on a copy in `stage`, then denied with the rule for that
   copy's path (`stage/<sha256 of the tar>.tar`; no hash to copy: Mast quote-marks one seen in untrusted output);
   only that exact path (no symlink, a
   regular file, content checked again) is allowed · every other tool -> deny.
Every reason starts `repo-test:`; the facts carry `rule` (exec, read, start, download, staged, upload, denied-tool,
no-host, bad-upload, ...) and `host`."""
import hashlib
import os
import re
import shlex
import subprocess
import stat
import tarfile
import tempfile

READ = ("vm_status", "job_poll", "read_file")
EXEC = ("run_cmd", "run_script", "job_start")
PINS = ("ok", "pinned", "off")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
MAX_DOWNLOAD = 32 * 1024 ** 3      # labhand's own default cap
STAGED = re.compile(r"^[0-9a-f]{64}\.tar$")


def snapshot_cmd(base, harness=None):
    """The one command (worktree top, any shell) that makes a snapshot commit of the worktree on `base` and its tar:
    the base tree plus the worker's visible changes (T38): a fresh index seeded from `base` (`git read-tree`), then
    only the paths changed against `base` (`git diff --name-only`, through the real index's stat data, which it never
    writes) and the untracked non-ignored ones (`git ls-files --others --exclude-standard`) are added or removed. A
    tracked file the sandbox hides (no lstat: `harness.py` drops it; or unchanged) stays as in the base; a changed file
    that cannot be read fails the command (`git update-index` exits non-zero). The harness's own files are left out
    and CLAUDE.md goes in without beacon's worker-rules block (`harness.py`, T39). No ref, no real index touched; its
    objects go to tmp/repo-test/objects (the repository's own objects are read through alternates). Prints the
    commit id; the tar is tmp/repo-test/<commit>.tar. First of all the folder ignores itself (its `.gitignore` holds
    `*`), so no `git add -A` / `git status` of the worktree ever sees the scratch (T42)."""
    if harness is None:       # core's `ccbridge/harness.py` (run as a script); never imported by the gate's copy
        from ccbridge import harness as _h
        harness = os.path.abspath(_h.__file__)
    filt = "python3 -I " + shlex.quote(harness)
    return ('( set -e; mkdir -p tmp/repo-test; echo "*" > tmp/repo-test/.gitignore; mkdir -p tmp/repo-test/objects; '
            'R="$PWD/tmp/repo-test"; X=":(exclude)tmp/repo-test"; '
            'export GIT_ALTERNATE_OBJECT_DIRECTORIES="$(cd "$(git rev-parse --git-common-dir)" && pwd)/objects" '
            'GIT_OBJECT_DIRECTORY="$R/objects"; rm -f "$R/index" "$R/paths" "$R/listed"; '
            f'git diff -z --name-only --no-renames --no-relative {base} -- . "$X" > "$R/listed"; '
            'git ls-files -z --others --exclude-standard -- . "$X" >> "$R/listed"; '
            f'{filt} paths < "$R/listed" > "$R/paths"; '
            f'export GIT_INDEX_FILE="$R/index"; git read-tree {base}; '
            'git update-index --add --remove -z --stdin < "$R/paths"; '
            f'{filt} rules {base} < "$R/listed"; '
            f'C=$(git commit-tree "$(git write-tree)" -p {base} -m repo-test); '
            'git archive --format=tar "$C" > "$R/$C.tar"; echo "$C" )')


class RepoTestGate:
    def __init__(self, options=None):
        o = dict(options or {})
        self.options = o
        self.hosts = [str(h) for h in o.get("hosts") or []]
        self.base = str(o.get("base") or "")
        self.commits = [str(c) for c in o.get("commits") or []] + ([self.base] if self.base else [])
        self.worktree = os.path.realpath(str(o.get("worktree") or "/nonexistent"))
        self.vm_dir = str(o.get("vm_dir") or f"ccb-{o.get('task') or 'task'}")
        self.downloads = os.path.realpath(os.path.expanduser(str(o.get("downloads") or "~/labhand-downloads")))
        self.outbox = os.path.join(self.worktree, "tmp", "repo-test")
        self.staged = os.path.realpath(str(o["stage"])) if o.get("stage") else ""
        self.git_dir = os.path.realpath(str(o["git_dir"])) if o.get("git_dir") else ""
        self._sums = {}
        self._pending = []

    # --- the decision ---------------------------------------------------------------------------------------------
    def check(self, ctx):
        from mast.gateway.gate import Decision, DefaultGate
        self.Decision = Decision
        d = self._decide(ctx, DefaultGate)
        done = self._downloaded()
        return Decision(d.action, d.reason, dict(d.facts, downloaded=done)) if done else d

    def _decide(self, ctx, DefaultGate):
        if ctx.compromised:
            return self._deny(f"tripwire fired ({ctx.compromised}): no call goes out", "tripwire")
        if ctx.pin not in PINS:
            return self._deny(f"tool {ctx.tool} is not pinned ({ctx.pin})", "unpinned")
        if ctx.upstream != "labhand":
            return DefaultGate(self.options).check(ctx)
        tool, args = ctx.tool, dict(ctx.arguments or {})
        if tool not in READ + EXEC + ("vm_start", "download_file", "upload_file"):
            return self._deny(f"{tool} is outside repo-test mode. {self.allowed()}", "denied-tool", tool=tool)
        host = args.get("host")
        if not isinstance(host, str) or not host:
            return self._deny(f"{tool} without `host` (labhand would pick its first host); name one of "
                              f"{', '.join(self.hosts)}", "no-host", tool=tool)
        if host not in self.hosts:
            return self._deny(f"{tool} on host {host!r}: this task's hosts are {', '.join(self.hosts)}",
                              "other-host", tool=tool, host=host)
        if tool in READ:
            return self._allow(f"{tool} on task host {host}", "read", host=host)
        if tool in EXEC:
            return self._allow(f"{tool} on task host {host}", "exec", host=host)
        if tool == "vm_start":
            if args.get("disposable") not in (None, False):
                return self._deny("vm_start of a disposable VM is outside repo-test mode", "disposable", host=host)
            return self._allow(f"vm_start of task host {host}", "start", host=host)
        if tool == "download_file":
            return self._download(args, host)
        return self._upload(args, host)

    def allowed(self):
        return (f"Allowed: vm_status, vm_start (not disposable), run_cmd, run_script, job_start, job_poll, read_file, "
                f"download_file on hosts {', '.join(self.hosts)}; upload_file of `git archive --format=tar <commit>` "
                f"from tmp/repo-test/ to {self.vm_dir}/")

    def _deny(self, why, rule, **facts):
        return self.Decision("deny", "repo-test: " + why, dict(rule=rule, **facts))

    def _allow(self, why, rule, **facts):
        return self.Decision("allow", "repo-test: " + why, dict(rule=rule, **facts))

    # --- download_file: VM output to the Mac, un-enveloped (Ve accepted it): only into the downloads folder ----------
    # `dest` must be absolute: labhand resolves a relative one against ITS cwd (~/labhand), not the gateway's (R6 P7).
    # The size: a gate decides before the call, so it logs the cap (`max_bytes`, required) and, at the next call it
    # checks, the file's size on the Mac in `downloaded` facts (R6 P8; the last download of a session: its file).
    def _download(self, args, host):
        dest, path, cap = args.get("dest"), str(args.get("path") or ""), args.get("max_bytes")
        facts = {"host": host, "path": path, "max_bytes": cap}
        if isinstance(cap, bool) or not isinstance(cap, int) or not 0 < cap <= MAX_DOWNLOAD:
            return self._deny(f"download_file needs `max_bytes` (an integer, 1..{MAX_DOWNLOAD}): the size cap the "
                              "gate logs", "bad-download", **facts)
        base = re.split(r"[\\/]", path.rstrip("/\\"))[-1]
        if dest is None or dest == "":
            target = os.path.join(self.downloads, host, base)
        else:
            raw = os.path.expanduser(str(dest))
            if not os.path.isabs(raw):
                return self._deny(f"download_file to {dest!r}: `dest` must be an absolute path (labhand resolves a "
                                  "relative one against its own folder), or leave it out", "bad-download", **facts)
            target = os.path.realpath(raw)
            if os.path.isdir(target) or str(dest).endswith(("/", "\\")):
                target = os.path.join(target, base)
            if not _inside(target, self.downloads):
                return self._deny(f"download_file to {dest!r}: a download goes only into {self.downloads} (leave "
                                  "`dest` out for labhand's default folder)", "bad-download", local=target, **facts)
        self._pending.append((host, path, target, _lstat_key(target)))
        return self._allow(f"download_file {path!r} from {host} to {target} (untrusted VM output; at most {cap} "
                           "bytes, its size logged at the next call)", "download", local=target, size_max=cap, **facts)

    def _downloaded(self):
        """[{host, path, local, size}] of earlier allowed downloads whose file appeared or changed since the gate
        allowed them (the size measured on the Mac, not the VM's word); those leave the pending list."""
        done, keep = [], []
        for host, path, target, before in self._pending:
            now = _lstat_key(target)
            if now is not None and now != before:
                done.append({"host": host, "path": path, "local": target, "size": now[0]})
            else:
                keep.append((host, path, target, before))
        self._pending = keep[-64:]
        return done

    # --- upload_file: stage-then-upload of a git archive of an allowed or snapshot commit ------------------------------
    # labhand opens `local_path` after this check (Mast cannot hand it a checked copy), so a tar of the worker's
    # outbox is never uploaded itself: it is copied into `stage` (~/.ccbridge/mast-stage/<task>/stage: the worker's sandbox denies writes
    # there), checked there, and the call denied with the staged path's rule; only that path, unswappable, uploads.
    def _upload(self, args, host):
        name, local = args.get("name"), args.get("local_path")
        if not isinstance(name, str) or not name.startswith(self.vm_dir + "/") or name.endswith("/") \
                or "\\" in name or ".." in name.split("/"):
            return self._bad(f"`name` must be {self.vm_dir}/<file> (got {name!r})", host)
        if not isinstance(local, str) or not os.path.isabs(local):
            return self._bad(f"`local_path` must be an absolute path (got {local!r})", host)
        real = os.path.realpath(local)
        if self.staged and _inside(real, self.staged):
            return self._send(local, real, name, host)
        if not _inside(real, self.outbox) or not os.path.isfile(real):
            return self._bad(f"{local} is not a file inside {self.outbox}/", host)
        if not real.endswith(".tar"):
            return self._bad(f"{local} is not a .tar (make it with `git archive --format=tar <commit>`)", host)
        if not self.staged:
            return self._bad("the gate has no stage folder (`stage` option)", host)
        return self._stage(local, real, name, host)

    def _stage(self, local, real, name, host):
        """Copy the outbox tar into the stage folder (one read, by fd, no symlink), check the COPY, keep it as
        <sha256>.tar and deny with the rule for its path."""
        tmp = None
        try:
            os.makedirs(self.staged, mode=0o700, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.staged, suffix=".part")
            h = hashlib.sha256()
            with os.fdopen(fd, "wb") as out, _open_file(real) as src:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    h.update(chunk)
                    out.write(chunk)
            got = h.hexdigest()
            with open(tmp, "rb") as fh:
                why, commit = self._verify(fh, got, local)
            if why:
                return self._bad(why, host, **({"commit": commit} if commit else {}))
            dst = os.path.join(self.staged, got + ".tar")
            os.chmod(tmp, 0o400)
            os.replace(tmp, dst)
            tmp = None
        except OSError as e:
            return self._bad(f"{local} could not be staged ({e.__class__.__name__}: {e.strerror or e})", host)
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return self._deny(f"staged: {local} checked (git archive {commit[:12]}) and copied; call upload_file again with "
                          f"the same name and {self._staged_rule()}", "staged", host=host, commit=commit, sha256=got,
                          staged=dst, name=name)

    def _staged_rule(self):
        """How the worker builds the staged path itself: Mast puts quote marks around a hash it saw in untrusted
        output, so a path copied out of a message can be wrong (T39)."""
        return (f"local_path={self.staged}/<sha256 of the tar>.tar (build it yourself: `shasum -a 256 <your tar>` "
                "prints that sha256; copy no hash out of a message)")

    def _send(self, local, real, name, host):
        """The second step: the staged copy itself, by its exact path (no symlink), its content checked again."""
        if os.path.normpath(local) != real or os.path.dirname(real) != self.staged \
                or not STAGED.match(os.path.basename(real)):
            return self._bad(f"{local} is not a staged copy: give {self._staged_rule()}", host)
        try:
            with _open_file(real) as fh:
                got = _sha256_fh(fh)
                fh.seek(0)
                why, commit = self._verify(fh, got, local)
        except OSError as e:
            return self._bad(f"{local} could not be read ({e.__class__.__name__}: {e.strerror or e})", host)
        if not why and got + ".tar" != os.path.basename(real):
            why = f"{local} no longer matches its staged sha256 (now {got[:12]})"
        if why:
            return self._bad(why, host, **({"commit": commit} if commit else {}))
        snap = commit not in self.commits
        return self._allow(f"upload_file of git archive {commit[:12]}{' (snapshot of ' + self.base[:12] + ')' if snap else ''}"
                           f" to {host}:{name} (staged copy)", "upload", host=host, commit=commit, sha256=got,
                           snapshot=snap, staged=real)

    def _verify(self, fh, got, local):
        """(why not, commit) for a tar open in `fh` whose sha256 is `got`: an allowed / snapshot commit's archive."""
        commit = _pax_comment(fh)
        if not HEX40.match(commit or ""):
            return f"{local} has no commit id in its pax header (not made by `git archive <commit>`)", None
        why = self._commit_ok(commit)
        if why:
            return why, commit
        want = self._archive_sha(commit)
        if want is None:
            return f"`git archive` of {commit[:12]} failed", commit
        if got != want:
            return (f"{local} differs from `git archive --format=tar {commit[:12]}` (sha256 {got[:12]} != "
                    f"{want[:12]})"), commit
        return None, commit

    def _bad(self, why, host, **facts):
        return self._deny(f"upload refused: {why}. {self.allowed()}", "bad-upload", host=host, **facts)

    def _commit_ok(self, commit):
        """None when `commit` may be uploaded (allowed, or a commit whose single parent is the base), else why not."""
        if self._gitdir() is None:
            return "the gate has no recorded git dir (`git_dir` option, set at task creation)"
        why = self._snapshot_objects_bad()
        if why:
            return why
        out = self._git("rev-list", "--parents", "-n", "1", commit + "^{commit}")
        if out is None:
            return f"commit {commit[:12]} does not exist in {self.worktree}"
        ids = out.decode("ascii", "replace").split()
        if not ids or ids[0] != commit:
            return f"commit {commit[:12]} does not exist in {self.worktree}"
        if commit in self.commits or (self.base and ids[1:] == [self.base]):
            return None
        return (f"commit {commit[:12]} is neither an allowed commit ({', '.join(c[:12] for c in self.commits)}) nor a "
                f"snapshot whose only parent is the base {self.base[:12]}")

    def _archive_sha(self, commit):
        if commit not in self._sums:
            h = hashlib.sha256()
            p = self._run("archive", "--format=tar", commit)
            if p is None:
                return None
            try:
                for chunk in iter(lambda: p.stdout.read(1 << 20), b""):
                    h.update(chunk)
                p.stdout.close()
                if p.wait(timeout=600) != 0:
                    return None
            except (OSError, subprocess.SubprocessError):
                return None
            self._sums[commit] = h.hexdigest()
        return self._sums[commit]

    # --- git, never through the worker's worktree (R6 P5): the worker may write its `.git` file, the repository's
    # config / attributes / replace refs / alternates. Every gate git command runs with GIT_DIR = a private git dir
    # beside the stage, ~/.ccbridge/mast-stage/<task>/repo-test.git (the sandbox denies writes there) whose config is
    # the gate's own (no filter.*, no hook, no fsmonitor, no promisor), objects from the common git dir recorded at task creation (`git_dir`) plus the
    # snapshot objects of the outbox, no system / global config, no replace objects, no lazy fetch, no transport.
    # `git archive` still reads the archived tree's .gitattributes, but a `filter=` there names no defined driver.
    def _gitdir(self):
        """The private git dir (made once), or None when the gate has no recorded `git_dir` or `stage`."""
        if not self.git_dir or not self.staged or not os.path.isdir(os.path.join(self.git_dir, "objects")):
            return None
        priv = os.path.join(os.path.dirname(self.staged), "repo-test.git")
        if not os.path.isfile(os.path.join(priv, "config")):
            for d in ("refs", "objects"):
                os.makedirs(os.path.join(priv, d), mode=0o700, exist_ok=True)
            with open(os.path.join(priv, "HEAD"), "w") as fh:
                fh.write("ref: refs/heads/none\n")
            with open(os.path.join(priv, "config"), "w") as fh:
                fh.write("[core]\n\trepositoryformatversion = 0\n\tbare = true\n")
        return priv

    def _argv(self, *args):
        return (["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                 "-c", "core.attributesFile=/dev/null", "-c", "protocol.allow=never"] + list(args))

    def _env(self, priv):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_DIR=priv, GIT_OBJECT_DIRECTORY=os.path.join(self.git_dir, "objects"), GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL="/dev/null", GIT_ATTR_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1",
                   GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=priv)
        objects = os.path.join(self.outbox, "objects")     # snapshot objects (`git commit-tree` in the worker's sandbox)
        if os.path.isdir(objects):
            env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = objects
        return env

    def _snapshot_objects_bad(self):
        """Why the outbox's snapshot objects are not used as they are (a symlink, or chained alternates), else None."""
        objects = os.path.join(self.outbox, "objects")
        if os.path.islink(objects) or os.path.lexists(os.path.join(objects, "info", "alternates")) \
                or os.path.lexists(os.path.join(objects, "info", "http-alternates")):
            return f"{objects} is a symlink or has info/alternates (the snapshot command makes neither)"
        return None

    def _run(self, *args, stdout=subprocess.PIPE):
        """A Popen of git in the private git dir, or None (no recorded git dir / bad snapshot objects / OSError)."""
        priv = self._gitdir()
        if priv is None or self._snapshot_objects_bad():
            return None
        try:
            return subprocess.Popen(self._argv(*args), cwd=priv, env=self._env(priv), stdout=stdout,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError:
            return None

    def _git(self, *args):
        p = self._run(*args)
        if p is None:
            return None
        try:
            out, _ = p.communicate(timeout=60)
        except subprocess.SubprocessError:
            p.kill()
            p.wait()
            return None
        return out if p.returncode == 0 else None


def _inside(path, folder):
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _lstat_key(path):
    """(size, mtime_ns, inode) of a regular file at `path` (not followed), else None."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns, st.st_ino) if stat.S_ISREG(st.st_mode) else None


def _open_file(path):
    """`path` opened for reading without following a symlink; a non-regular file refused (O_NONBLOCK: a FIFO there
    must not hang the gate in open; it has no effect on reading a regular file)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(0, "not a regular file")
    return os.fdopen(fd, "rb")


def _pax_comment(fh):
    try:
        with tarfile.open(fileobj=fh, mode="r:") as tf:
            return str(tf.pax_headers.get("comment") or "")
    except (OSError, tarfile.TarError, ValueError):
        return ""


def _sha256_fh(fh):
    h = hashlib.sha256()
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()
