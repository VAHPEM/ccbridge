#!/usr/bin/env python3
"""outgoing.py <repository>...: what `git push` would send, scanned for secrets and private data before it is sent.

It fetches, takes what the current branch has beyond its upstream (commit texts, added lines, names of new files) and
scans exactly that: secrets with Betterleaks (pinned, its check against services off), private data with the patterns
below. It writes nothing to the repository but the fetch. A finding is printed without its value.

Exit codes: 0 clean, 1 findings, 2 could not scan. README.md has the details. Standard library only, Python 3.12."""
import argparse
import getpass
import grp
import io
import json
import os
import platform
import pwd
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from outgoing_git import (BRANCH_NAME, FILE_NAME, HEADER, MESSAGE, CannotScan, Outgoing, git, sha256,  # noqa: E402
                          upstream_of)

PIN_FILE = os.path.join(HERE, "betterleaks.json")
ALLOW_FILE = os.path.join(HERE, "allow.txt")
NAMES_ENV = "OUTGOING_SCAN_NAMES"
TOOLS_ENV = "OUTGOING_SCAN_TOOLS"
CLEAN, FINDINGS, NOT_SCANNED = 0, 1, 2
LEAKS_EXIT = 77             # Betterleaks' own exit code for "found something"; its default 1 also means "failed"
SCAN_SECONDS = 1800
MAX_ARCHIVE = 100 * 1024 * 1024
# A made-up token on the last line: when Betterleaks does not report it, it did not read everything.
CANARY = "".join(("ghp_", "aB3dE5fG7hI9jK1mN3", "pQ5rS7tU9vW1xY3zA5")).encode()


# ---- Betterleaks: the pin, the install step, the run

def load_pin():
    with open(PIN_FILE, encoding="utf-8") as f:
        return json.load(f)


def platform_key():
    machine = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    return "%s_%s" % (platform.system().lower(), machine)


def pinned(pin):
    entry = pin["platforms"].get(platform_key())
    if not entry:
        raise CannotScan("no pinned Betterleaks for this platform (%s)" % platform_key())
    return entry


def tools_dir(given=None):
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.abspath(given or os.environ.get(TOOLS_ENV) or os.path.join(data, "outgoing-scan"))


def program_path(tools, pin):
    return os.path.join(tools, "betterleaks-" + pin["version"], "betterleaks")


def refuse_shared(*paths):
    """Who can write to the program or its folders decides what runs here and reads the outgoing text."""
    for path in paths:
        info = os.stat(path)
        others = info.st_mode & 0o002 or (info.st_mode & 0o020 and not own_group(info.st_gid))
        if others or info.st_uid not in (os.getuid(), 0):
            raise CannotScan("the tools folder or the program in it belongs to another user or can be written by others: "
                             "use a folder of your own, or take that right away (chmod -R go-w)")


def own_group(gid):
    """Is this user the only member? Many Linux systems give each user such a group, and folders it may write to."""
    try:
        members = set(grp.getgrgid(gid).gr_mem) | {p.pw_name for p in pwd.getpwall() if p.pw_gid == gid}
        return members == {pwd.getpwuid(os.getuid()).pw_name}
    except KeyError:
        return False


def install(tools, archive=None):
    """Fetch the pinned archive (or take `archive`), check both checksums, then put the program in place in one step."""
    pin = load_pin()
    entry = pinned(pin)
    try:
        if archive:
            with open(archive, "rb") as f:
                data = f.read(MAX_ARCHIVE + 1)
        else:
            with urllib.request.urlopen(pin["url"].format(platform=platform_key()), timeout=60) as answer:
                data = answer.read(MAX_ARCHIVE + 1)
    except OSError as e:
        raise CannotScan("could not get the Betterleaks archive (%s)" % type(e).__name__)
    if sha256(data) != entry["archive_sha256"]:
        raise CannotScan("WRONG CHECKSUM of the Betterleaks archive: got %s, pinned %s; nothing was installed"
                         % (sha256(data), entry["archive_sha256"]))
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        program = tar.extractfile("betterleaks").read()
    if sha256(program) != entry["program_sha256"]:
        raise CannotScan("WRONG CHECKSUM of the program inside the archive; nothing was installed")
    target = program_path(tools, pin)
    for folder in (tools, os.path.dirname(target)):
        os.makedirs(folder, mode=0o700, exist_ok=True)
        refuse_shared(folder)
    fd, part = tempfile.mkstemp(dir=os.path.dirname(target))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(program)
        os.chmod(part, 0o755)
        os.replace(part, target)
    except BaseException:
        os.unlink(part)
        raise
    return target


def checked_program(tools):
    """The installed program, its checksum compared. Called right before each run, too: the fetch takes its time."""
    pin = load_pin()
    entry = pinned(pin)
    path = program_path(tools, pin)
    try:
        refuse_shared(tools, os.path.dirname(path), path)
        with open(path, "rb") as f:
            found = sha256(f.read())
    except OSError:
        raise CannotScan("Betterleaks %s is not installed in the tools folder: run `outgoing.py --install`" % pin["version"])
    if found != entry["program_sha256"]:
        raise CannotScan("WRONG CHECKSUM of the installed Betterleaks: got %s, pinned %s"
                         % (found, entry["program_sha256"]))
    return path


def scan_command(program):
    """Both provider stages are off by explicit flags, which win over the environment (docs/scanning.md, "Provider modes").
    Markers in the text that would silence a finding are ignored: only our allow list, with its reasons, does that."""
    return [program, "stdin", "--validate=false", "--analyze=false", "--redact=100", "--no-allow-signatures",
            "--silent", "--no-color", "--exit-code=%d" % LEAKS_EXIT, "--output=-"]


def scan_environment():
    """Nothing is inherited: BETTERLEAKS_* could turn the check against services on, or bring another rule set."""
    return {"LC_ALL": "C"}


def matches(finding):
    """The finding itself and its components: of an AWS pair the finding is the key id, a component the secret key."""
    yield finding["match"], finding["location"]
    for some in finding.get("component_sets") or []:
        for component in some.get("components") or []:
            yield component["match"], component["location"]


def matched_values(match, place, lines):
    """The value of a match, which the report holds only as a sha256. When no part of the place fits that: all its words."""
    region = b"\n".join(lines[max(place["start_line"], 1) - 1:place["end_line"]])
    words = re.findall(rb"[^\s\"'`=]{6,}", region)
    if "start_column" in place and "end_column" in place:       # in bytes, from 1, the last one included
        after = len(lines[place["end_line"] - 1]) - place["end_column"]
        exact = region[place["start_column"] - 1:len(region) - after]
        before, _, behind = match.get("full", "").encode().partition(b"REDACTED")
        words.insert(0, exact[len(before):len(exact) - len(behind)])
    return next(([w] for w in words if sha256(w) == match.get("fingerprint")), words)


def run_betterleaks(program, text, canary_line):
    """Its findings as (rule, hash of the value or "", first line, last line, [values]). Raises unless it surely read all
    of `text`."""
    try:
        done = subprocess.run(scan_command(program), input=text, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env=scan_environment(), cwd=os.path.dirname(program), timeout=SCAN_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CannotScan("Betterleaks did not run (%s)" % type(e).__name__)
    if done.returncode not in (0, LEAKS_EXIT):
        raise CannotScan("Betterleaks failed with exit code %d" % done.returncode)
    try:
        report = json.loads(done.stdout.decode("utf-8", "replace"))
        state = report["scan"]["state"]
        lines, found = text.split(b"\n"), []
        for f in report["findings"]:
            parts = list(matches(f))
            value_hash = f["match"].get("fingerprint") or ""
            if len(parts) > 1:          # another secret key beside the same key id is another value
                value_hash = sha256(" ".join([value_hash] + sorted({m["fingerprint"] for m, _ in parts[1:]})).encode())
            found.append((f["rule_id"], value_hash, f["location"]["start_line"], f["location"]["end_line"],
                          [v for m, place in parts for v in matched_values(m, place, lines)]))
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        raise CannotScan("Betterleaks gave a report this script cannot read")
    if state != "complete":
        raise CannotScan("Betterleaks did not finish its scan")
    if not any(first == canary_line for _, _, first, _, _ in found):
        raise CannotScan("Betterleaks did not report the test token on the last line: it did not read everything")
    return sorted((f for f in found if f[2] != canary_line), key=lambda f: (f[2], f[0]))    # its own order varies


# ---- private data: our own patterns

PLACEHOLDERS = {"user", "username", "you", "yourname", "your-name", "name", "me", "someone", "somebody", "example", "runner",
                "ubuntu", "linuxbrew", "shared", "public", "u", "x"}
COMMON_HOSTS = {"localhost", "ubuntu", "debian", "fedora", "raspberrypi", "linux", "mac", "macbook", "server", "desktop",
                "laptop", "host", "box", "runner", "test"}
STANDARD_RANGES = {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10"}
# The end of a character written as an escape (\n, \0, \033, \x27, \u003E): its last letter or digit is no part of a word.
ESCAPE = r"(?:(?<=\\[0abefnrstv])|(?<=\\[0-7]{3})|(?<=\\x[0-9A-Fa-f]{2})|(?<=\\u[0-9A-Fa-f]{4}))"
# A home folder may follow a compiler's flag (-I/home/...) or an escape (\n/home/...); JSON may write \/ for /,
# so what stands before the backslashes counts (https:\/\/example.com\/home\/about is none).
# Group 1 is the folder, group 2 the name.
HOME = re.compile(r"(?:%(start)s(?:\\*/var)?(?=\\*/home\\*/)"
                  r"|(?:%(start)s|\\{0,8}/mnt\\{0,8}/[a-z])(?=\\*/Users\\*/)"
                  r"|(?:\b|%(escape)s)[A-Za-z]:(?=[\\/]+Users[\\/]))"
                  r"([\\/]+(?:home|Users)[\\/]+([A-Za-z0-9_][A-Za-z0-9._-]*))"
                  % {"escape": ESCAPE, "start": r"(?:(?<![\w.\\-])|%(e)s|(?:(?<![\w-])|%(e)s)-[A-Za-z]+)" % {"e": ESCAPE}})
TAILNET = re.compile(r"(?:(?<![\w-])|%s)(?:[a-z0-9-]+\.)*(tail[0-9a-f]{4,}|[a-z]+-[a-z]+)\.ts\.net\b" % ESCAPE, re.I)
OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
ADDRESS = re.compile(r"(?:(?<![\d.])|%(e)s)(?:10\.%(o)s|172\.(?:1[6-9]|2\d|3[01])|192\.168|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
                     r"\.%(o)s\.%(o)s(?!\d|\.\d)(/\d+)?" % {"o": OCTET, "e": ESCAPE})
# Not private data but nothing Betterleaks knows: who has the topic's name can read and write it.
NTFY = re.compile(r"\bntfy\.sh/[A-Za-z0-9_-]{6,}")


def word(text):
    return re.compile(r"(?:(?<!\w)|%s)%s(?!\w)" % (ESCAPE, re.escape(text)), re.I)


def load_names(path):
    """[(rule, pattern)] of the private file: a literal name per line, or `re:` and a regular expression."""
    rules = []
    try:
        with open(path, encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                rule = "private-name-%d" % number       # the line, never the name
                try:
                    pattern = re.compile(line[3:].strip(), re.I) if line.startswith("re:") else word(line)
                except re.error:
                    raise CannotScan("line %d of the names file is not a valid regular expression" % number)
                if pattern.search(""):
                    raise CannotScan("line %d of the names file matches everything" % number)
                rules.append((rule, pattern))
    except (OSError, UnicodeDecodeError) as e:
        raise CannotScan("could not read the names file (%s)" % type(e).__name__)
    if not rules:
        raise CannotScan("the names file holds no names")
    return rules


def this_machine():
    """(login, [(rule, pattern)]) of the machine it runs on: they need not be written down anywhere."""
    try:
        login = getpass.getuser()
    except Exception:       # no login name in this environment: KeyError or OSError, by Python version
        login = ""
    rules = []
    host = socket.gethostname().split(".")[0]
    if len(host) >= 3 and host.lower() not in COMMON_HOSTS:
        rules.append(("host-name", word(host)))
    # this user's own home folder is looked for whatever stands before it
    homes = {os.path.expanduser("~").rstrip("/")} | ({"/home/" + login, "/Users/" + login} if login else set())
    for home in sorted(homes):
        if home.count("/") >= 2:
            rules.append(("home-folder", re.compile(re.escape(home).replace("/", r"\\{0,8}/") + r"(?![\w-])")))
    return login, rules


def private_finds(line, login, rules):
    """(group, rule, value) of one line."""
    for m in HOME.finditer(line):
        if m.group(2).rstrip(".").lower() not in PLACEHOLDERS:
            yield "private", "home-folder", m.group(1)
    for m in TAILNET.finditer(line):
        if not re.match(r"(?:your|my|example|some)-|tailnet-name$", m.group(1), re.I):
            yield "private", "tailnet-name", m.group(0)
    for m in ADDRESS.finditer(line):
        if m.group(0) not in STANDARD_RANGES:
            yield "private", "private-address", m.group(0)
    for m in NTFY.finditer(line):
        yield "secret", "ntfy-topic", m.group(0)
    for rule, pattern in rules:
        for m in pattern.finditer(line):
            yield "private", rule, m.group(0)


SUSPECT_NAME = re.compile(r"(?:^|/)(?:\.env(?:\.[^/]*)?|[^/]*\.(?:env|pem|key|p12|pfx|jks|keystore|kdbx|ppk|sqlite3?|db3?)"
                          r"|id_(?:rsa|dsa|ecdsa|ed25519)|(?:[^/]*[-_.])?(?:secrets?|credentials?)"
                          r"(?:\.(?:json|ya?ml|toml|ini|txt|cfg|conf))?)$", re.I)


# ---- findings

def shown(text):
    """For the terminal: no control characters."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "backslashreplace")
    return "".join(ch if ch.isprintable() else "\\x%02x" % ord(ch) for ch in text)


class Withheld:
    """The found values. Every name and subject goes through `show` before it is printed."""

    def __init__(self):
        self.values = set()

    @staticmethod
    def plain(text):
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        return re.sub(r"[\\/]+", "/", text).casefold()         # JSON and Windows write a folder in other ways

    def add(self, values):
        self.values.update(self.plain(v) for v in values if v)

    def show(self, text, what, limit=None):
        plain = self.plain(text)
        return "(%s withheld)" % what if any(v in plain for v in self.values) else shown(text)[:limit]


class Finding:
    def __init__(self, group, rule, place, value_hash):
        self.group, self.rule, (self.where, self.path, self.line) = group, rule, place
        path = self.path if isinstance(self.path, bytes) else self.path.encode()
        self.key = (rule, path, value_hash)
        self.fingerprint = sha256(b"\0".join((rule.encode(), path, value_hash.encode())))[:20]


def all_findings(out, tools, login, rules, withheld):
    canary_line = len(out.lines) + 1
    leaks = run_betterleaks(checked_program(tools), b"\n".join(out.lines + [CANARY]) + b"\n", canary_line)
    found = []
    for rule, value_hash, first, last, values in leaks:
        withheld.add(values)
        lines = range(max(first, 1), min(max(first, last), len(out.lines)) + 1)
        place = next((out.places[n - 1] for n in lines if out.places[n - 1]), ("unknown place", "", None))
        found.append(Finding("secret", rule, place, value_hash or sha256(b"\n".join(out.lines[n - 1] for n in lines))))
    for line, place in zip(out.lines, out.places):
        if place:
            for group, rule, value in private_finds(line.decode("utf-8", "replace"), login, rules):
                withheld.add([value])
                found.append(Finding(group, rule, place, sha256(value.encode("utf-8", "replace"))))
    for path, where in out.new_files.items():
        if SUSPECT_NAME.search(path.decode("utf-8", "replace")):
            found.append(Finding("file", "key-database-or-env-file", (where, path, None), ""))
    once = {}
    for f in found:             # the same value in the same file: its first place
        once.setdefault(f.key, f)
    return list(once.values())


def load_allowed(paths):
    allowed = {}
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                for number, line in enumerate(f, 1):
                    if not line.strip() or line.startswith("#"):
                        continue
                    fingerprint, _, reason = line.strip().partition(" ")
                    if not re.fullmatch(r"[0-9a-f]{20}", fingerprint) or not reason.strip():
                        raise CannotScan("line %d of the allow list is not `<fingerprint> <reason>`" % number)
                    allowed[fingerprint] = reason.strip()
        except (OSError, UnicodeDecodeError) as e:
            raise CannotScan("could not read the allow list (%s)" % type(e).__name__)
    return allowed


class Scan:
    """What was found in one repository, not yet printed. `withheld` gets the found values."""

    def __init__(self, repo, tools, names_rules, withheld):
        checked_program(tools)
        if not os.path.isdir(repo):
            raise CannotScan("no such folder")
        self.branch, self.upstream, base, head, other_name = upstream_of(repo)
        # with push.default=current, or a push by hand, a branch named unlike its upstream is new at the remote
        self.out = Outgoing(repo, base, head, self.branch if other_name else None)
        self.behind = git(repo, "rev-list", "--count", head + ".." + base).decode().strip()
        login, rules = this_machine()
        rules += names_rules
        for name in (self.branch, self.upstream, folder_name(repo)):        # printed, though not all of it is sent
            withheld.add(value for _, _, value in private_finds(name, login, rules))
        self.found = all_findings(self.out, tools, login, rules, withheld) if self.out.lines else []


def folder_name(repo):
    return os.path.basename(os.path.abspath(repo))


def report(done, allowed, withheld, say):
    """Say one repository's result; its exit code. Only for when `withheld` has the values of every repository."""
    out, found = done.out, done.found
    say("   %s -> %s: ahead %d, behind %s" % (withheld.show(done.branch, "name"), withheld.show(done.upstream, "name"),
                                              len(out.commits), done.behind))
    if not out.lines:
        say("   nothing to send")
        return CLEAN
    for commit, subject in out.subjects[-6:]:
        say("   %s %s" % (commit, withheld.show(subject, "subject", 100)))
    say("   scanned: %d commits, %d files, %d new files, %d lines"
        % (len(out.commits), len(out.files), len(out.new_files), out.scanned))
    open_finds = [f for f in found if f.fingerprint not in allowed]
    for group, title in (("secret", "secrets"), ("private", "private data"), ("file", "files that should not be sent")):
        some = [f for f in open_finds if f.group == group]
        say("   %s: %d" % (title, len(some)))
        for f in some:
            own_word = f.path in (MESSAGE, HEADER, FILE_NAME, BRANCH_NAME)
            say("      %s  %s %s%s  [%s]" % (f.rule, f.where, f.path if own_word else withheld.show(f.path, "name"),
                                             "" if f.line is None else ":%d" % f.line, f.fingerprint))
    if len(found) > len(open_finds):
        say("   on the allow list: %d" % (len(found) - len(open_finds)))
    for where, path in out.unscanned:
        say("   NOT SCANNED: %s %s is kept in Git LFS, only its pointer was read" % (where, withheld.show(path, "name")))
    if out.unscanned:
        return NOT_SCANNED
    return FINDINGS if open_finds else CLEAN


def run(argv, say):
    parser = argparse.ArgumentParser(prog="outgoing.py", description="Scan what `git push` would send.",
                                     epilog="Exit codes: 0 clean, 1 findings, 2 could not scan.")
    parser.add_argument("repo", nargs="*", help="repository folders")
    parser.add_argument("--install", action="store_true", help="install the pinned Betterleaks into the tools folder")
    parser.add_argument("--from", dest="archive", metavar="ARCHIVE", help="with --install: take this downloaded archive")
    parser.add_argument("--tools", metavar="DIR",
                        help="tools folder (or $%s; default ~/.local/share/outgoing-scan)" % TOOLS_ENV)
    parser.add_argument("--names", metavar="FILE", help="private file of names to look for (or $%s)" % NAMES_ENV)
    parser.add_argument("--allow", metavar="FILE", action="append", default=[], help="a further allow list")
    args = parser.parse_args(argv)
    if args.install == bool(args.repo) or (args.archive and not args.install):
        parser.error("give repository folders, or --install alone")
    tools = tools_dir(args.tools)
    if args.install:
        say("installed " + install(tools, args.archive))
        return CLEAN
    allowed = load_allowed([ALLOW_FILE] + args.allow)
    names = args.names or os.environ.get(NAMES_ENV)
    names_rules = load_names(names) if names else []
    if not names:
        say("no names file (--names or $%s): only the generic patterns and this machine's names" % NAMES_ENV)
    withheld, scans = Withheld(), []
    for repo in args.repo:      # all are scanned before the first line: a value of the last may stand in a name of the first
        try:
            scans.append(Scan(repo, tools, names_rules, withheld))
        except CannotScan as e:
            scans.append(e)
    results = []
    for repo, done in zip(args.repo, scans):
        say("== " + withheld.show(folder_name(repo), "name"))
        if isinstance(done, CannotScan):
            say("   COULD NOT SCAN: %s" % done)
            results.append(NOT_SCANNED)
        else:
            results.append(report(done, allowed, withheld, say))
        say("   result: " + ("clean", "FINDINGS", "NOT SCANNED")[results[-1]])
    return max(results)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        code = run(argv, print)
        sys.stdout.flush()
        return code
    except CannotScan as e:
        print("COULD NOT SCAN: %s" % e)
    except (Exception, KeyboardInterrupt) as e:     # Python's own exit code 1 would read as "findings"
        print("COULD NOT SCAN: %s at line %d" % (type(e).__name__, e.__traceback__.tb_lineno), file=sys.stderr)
    return NOT_SCANNED


if __name__ == "__main__":
    sys.exit(main())
