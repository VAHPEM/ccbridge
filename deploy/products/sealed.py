"""Secrets of a product, encrypted beside its code. Called by products.sh, which has the words `key` and `secrets`; ship.py uses `check`.

SOPS encrypts with age. Open text is only in memory: a folder in $XDG_RUNTIME_DIR for the editor, standard input for one value,
never an argument. Every message here names a line, never what is on it.
"""
import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

SHARE = Path(os.environ.get("PRODUCTS_SHARE") or Path.home() / ".local/share/products")
# The sum of sops is from sops-VERSION.checksums.txt of its release. age publishes no such list: its sum is the digest that the
# release itself shows for the file (https://api.github.com/repos/FiloSottile/age/releases/tags/VERSION).
# The sum of flux is from flux_VERSION_checksums.txt of its release; the controllers in flux/ belong to the same version.
# One line for each, version and sum: renovate/config.json looks for this form.
SOPS_VERSION, SOPS_SHA256 = "v3.13.3", "e5bec3346a873ae91d871550f3e698c1aad962aff462a080e40f25fde17fef6b"
AGE_VERSION, AGE_SHA256 = "v1.4.0", "63d2f666efd5456eff86c956449ecb322f2b6eb6c5a5af4714ebb318650867cd"
FLUX_VERSION, FLUX_SHA256 = "v2.10.2", "bb8d4e122bbd22224ecbbd519e0ef65d74e2468410f4293ad56926d1db769544"
TOOLS = {
    "sops": ("sops-" + SOPS_VERSION, "PRODUCTS_SOPS", None,
             "https://github.com/getsops/sops/releases/download/%s/sops-%s.linux.amd64" % (SOPS_VERSION, SOPS_VERSION),
             SOPS_SHA256),
    "age-keygen": ("age-keygen-" + AGE_VERSION, "PRODUCTS_AGE_KEYGEN", "age/age-keygen",
                   "https://github.com/FiloSottile/age/releases/download/%s/age-%s-linux-amd64.tar.gz" % (AGE_VERSION, AGE_VERSION),
                   AGE_SHA256),
    "flux": ("flux-" + FLUX_VERSION, "PRODUCTS_FLUX", "flux",
             "https://github.com/fluxcd/flux2/releases/download/%s/flux_%s_linux_amd64.tar.gz" % (FLUX_VERSION, FLUX_VERSION[1:]),
             FLUX_SHA256),
}
FILE = "deploy/secrets.sops.yaml"      # in a product's repository
REGEX = "^(data|stringData)$"          # what SOPS encrypts, as Flux advises
LARGEST = 1 << 20                      # bytes; Kubernetes takes no larger secret either
MEMORY = {"tmpfs", "ramfs"}
USE = 2

NAME = re.compile(r"[a-z](?:[a-z0-9-]{0,28}[a-z0-9])?")                       # a product, as in products.sh
SECRET = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,252}")


class Stop(Exception):
    """lasting: the same file fails the same way again. Without it the cause is outside (no network), and a later try may do."""

    def __init__(self, text, code=1, lasting=True):
        super().__init__(text)
        self.code, self.lasting = code, lasting


# --- the two programs

def tool(name):                        # the pinned program, fetched once into the user's own folder
    file, variable, member, url, wanted = TOOLS[name]
    given = os.environ.get(variable)
    path = Path(os.path.abspath(str(given or SHARE / file)))
    if os.access(str(path), os.X_OK):
        return str(path)
    if given:
        raise Stop("%s is not there" % given, lasting=False)
    print("fetching %s, once ..." % file, flush=True)
    try:
        SHARE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="fetch-", dir=str(SHARE)) as folder:
            packed, new = Path(folder) / "packed", Path(folder) / "new"
            if subprocess.run(["curl", "-fsSL", "-o", str(packed), url], stdin=subprocess.DEVNULL).returncode:
                raise Stop("cannot download %s" % file, lasting=False)
            if hashlib.sha256(packed.read_bytes()).hexdigest() != wanted:
                raise Stop("the checksum of %s is wrong, so it was not used" % file, lasting=False)
            if member:
                with tarfile.open(str(packed)) as archive, open(str(new), "wb") as out:
                    shutil.copyfileobj(archive.extractfile(member), out)
            else:
                packed.rename(new)
            new.chmod(0o755)
            os.replace(str(new), str(path))
    except (OSError, KeyError, AttributeError, tarfile.TarError) as error:
        raise Stop("cannot install %s: %s" % (file, error), lasting=False)
    return str(path)


# --- the shape of the encrypted file

SEALED = r"ENC\[AES256_GCM,data:[A-Za-z0-9+/]+={0,2},iv:[A-Za-z0-9+/]{43}=,tag:[A-Za-z0-9+/]{22}==,type:str\]"
TYPE = re.compile(r"type: (?:Opaque|kubernetes\.io/(?:tls|dockerconfigjson|basic-auth|ssh-auth))")
ENTRY = re.compile(r'    (?:([A-Za-z0-9._-]+)|"([A-Za-z0-9._-]+)"): ' + SEALED)
SOPS_LINES = {                         # what SOPS writes about itself, one pattern for each of its names
    "encrypted_regex": re.compile("    encrypted_regex: " + re.escape(REGEX)),
    "lastmodified": re.compile(r'    lastmodified: "[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"'),
    "mac": re.compile("    mac: " + SEALED),
    "version": re.compile(r"    version: [0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}"),
}
BEGIN, END = (" " * 12 + "-----%s AGE ENCRYPTED FILE-----" % word for word in ("BEGIN", "END"))
ARMOR = re.compile(r" {12}[A-Za-z0-9+/]{1,64}={0,2}")
RECIPIENT = re.compile(r"(?:        - |          )recipient: age1[a-z0-9]{20,4000}")


def check(raw, product):
    """Is this the encrypted secrets file of this product, and nothing else? Gives [(secret, {section: {names}})], or stops.

    Not a YAML reader but the one form that SOPS writes: whatever else YAML allows could hide an open value."""
    if len(raw) > LARGEST:
        raise Stop("%s is larger than 1 MiB" % FILE)
    lines = raw.decode("latin-1").split("\n")
    if lines[-1] == "":
        lines.pop()
    if not lines:
        raise Stop("%s is empty" % FILE)
    found, start = [], 0
    for number, line in enumerate(lines + ["---"]):
        if line == "---":
            found.append(one_secret(lines[start:number], start + 1, product, {name for name, _ in found}))
            start = number + 1
    return found


def bad(number, why):
    return Stop("%s, line %d: %s. The line itself is not shown." % (FILE, number, why))


def one_secret(lines, first, product, others):
    seen, about, sections, name = {}, {}, {}, None
    top = None
    at = 0
    while at < len(lines):
        line, number = lines[at], first + at
        at += 1
        if not line.startswith(" "):
            top = line.split(":")[0]
            if top in seen:
                raise bad(number, "this part is there twice")
            if line == "apiVersion: v1" or line == "kind: Secret" or TYPE.fullmatch(line):
                pass
            elif line == "metadata:" or line == "sops:":
                pass
            elif line == "data:" or line == "stringData:":
                sections[top] = set()
            else:
                raise bad(number, "only a Secret as SOPS writes it is allowed here, without comments or empty lines")
            seen[top] = number
        elif top in sections:
            entry = ENTRY.fullmatch(line)
            if not entry:
                raise bad(number, "this is not `NAME: ENC[...]`, so it is open, empty, a comment, or no text (a number needs quotes)")
            key = entry.group(1) or entry.group(2)
            if key in sections[top]:
                raise bad(number, "this name is there twice")
            sections[top].add(key)
        elif top == "metadata":
            said = re.fullmatch(r'    (name|namespace): ("?)([a-z0-9-]+)\2', line)
            if not said or said.group(1) in about:
                raise bad(number, "metadata holds `name` and `namespace`, once each, and nothing else")
            about[said.group(1)] = said.group(3)
            if said.group(1) == "namespace" and said.group(3) != product:
                raise bad(number, "the namespace is not %s" % product)
            if said.group(1) == "name":
                name = said.group(3)
                if not SECRET.fullmatch(name):
                    raise bad(number, "this is no name for a secret")
                if name == "db":
                    raise bad(number, "the secret db belongs to the database, the chart makes it")
                if name in others:
                    raise bad(number, "this secret is there twice")
        elif top == "sops":
            at = sops_part(lines, at - 1, first, seen)
        else:
            raise bad(number, "nothing belongs under this part")
    end = first + len(lines)
    for part in ("apiVersion", "kind", "metadata"):
        if part not in seen:
            raise bad(end, "the secret that ends here has no `%s`" % part)
    if "sops" not in seen:
        raise bad(end, "the secret that ends here is not encrypted")
    for part in ("name", "namespace"):
        if part not in about:
            raise bad(seen["metadata"], "the secret has no `%s`" % part)
    if not any(sections.values()):
        raise bad(end, "the secret that ends here holds nothing")
    for part in ("sops age",) + tuple("sops " + word for word in SOPS_LINES):
        if part not in seen:
            raise bad(seen["sops"], "SOPS left no `%s` here" % part[5:])
    return name, sections


def sops_part(lines, at, first, seen):
    """One entry under `sops:`, from lines[at] on; gives the index behind it."""
    line, word = lines[at], lines[at].strip().split(":")[0]
    if "sops " + word in seen:
        raise bad(first + at, "this part is there twice")
    seen["sops " + word] = first + at
    if word in SOPS_LINES and SOPS_LINES[word].fullmatch(line):
        return at + 1
    if line != "    age:":
        raise bad(first + at, "SOPS does not write this, or not with the settings of .sops.yaml here (%s)" % REGEX)
    at += 1
    people, last = 0, None
    while at < len(lines) and lines[at].startswith("        "):
        for part in range(2):          # one person: the public key and the sealed key of the file, in either order
            line = lines[at] if at < len(lines) else ""
            lead = "        - " if part == 0 else "          "
            if RECIPIENT.fullmatch(line) and line.startswith(lead):
                kind = "recipient"
            elif line == lead + "enc: |" and at + 1 < len(lines) and lines[at + 1] == BEGIN:
                kind = "enc"
                at += 2
                body = at
                while at < len(lines) and ARMOR.fullmatch(lines[at]):
                    at += 1
                if at == body or at >= len(lines) or lines[at] != END:
                    raise bad(first + min(at, len(lines) - 1), "this is not a key sealed by age")
            else:
                raise bad(first + min(at, len(lines) - 1), "this is not a public key with its sealed key")
            if part and kind == last:
                raise bad(first + at, "this part is there twice")
            last = kind
            at += 1
        people += 1
    if not people:
        raise bad(first + at - 1, "nobody can open this file")
    return at


# --- a person's key

def key_file():                        # where SOPS looks on Linux
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "sops/age/keys.txt"


def public_keys(path):
    done = subprocess.run([tool("age-keygen"), "-y", str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    keys = done.stdout.decode("ascii", "replace").split()
    if done.returncode or not keys or not all(re.fullmatch(r"age1[a-z0-9]{20,4000}", one) for one in keys):
        raise Stop("%s holds no key that age can read" % path)
    return keys


def make_key(words):
    if words:
        raise Stop("use: products.sh key", USE)
    path = key_file()
    if path.is_symlink() or path.exists():
        keys = public_keys(path)
        print("there is a key already, nothing was changed: %s" % path)
    else:
        program = tool("age-keygen")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(prefix=".new-", dir=str(path.parent)) as folder:
            new = Path(folder) / "keys.txt"
            # Its output is thrown away: a later age could print more than the public key.
            done = subprocess.run([program, "-o", str(new)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if done.returncode or not new.exists():
                raise Stop("age-keygen made no key")
            new.chmod(0o600)
            keys = public_keys(new)
            with open(str(new), "rb") as file:
                os.fsync(file.fileno())
            try:
                os.link(str(new), str(path))       # unlike a rename it never replaces a key made meanwhile
            except FileExistsError:
                raise Stop("another key was made meanwhile: %s" % path)
        print("your key is made: %s" % path)
    print("  Put a copy of this file into your password manager NOW: without a copy a lost disk loses all secrets.")
    print("  Its public half, for `.sops.yaml`, is no secret: age-keygen -y %s" % path)
    if any(one.startswith("age1pq1") for one in keys):
        print("  (it is long, about 2000 characters: it also withstands a quantum computer)")
    return 0


# --- the secrets of a product

def in_memory():
    """The folder for open text, or a refusal: it must be ours alone and lie in memory."""
    said = os.environ.get("XDG_RUNTIME_DIR") or ""
    if not said.startswith("/") or not os.path.isdir(said):
        raise Stop("$XDG_RUNTIME_DIR names no folder. Open text may lie only there, in memory: log in with a session of your own (ssh, not su)")
    folder = os.path.realpath(said)
    about = os.stat(folder)
    if about.st_uid != os.getuid() or about.st_mode & 0o077:
        raise Stop("$XDG_RUNTIME_DIR is not yours alone (mode 700)")
    if file_system(folder) not in MEMORY:
        raise Stop("$XDG_RUNTIME_DIR lies on a disk, not in memory")
    return folder


def file_system(folder):
    best, kind = "", ""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as file:
            for line in file:
                before, _, after = line.partition(" - ")
                point = re.sub(r"\\([0-7]{3})", lambda found: chr(int(found.group(1), 8)), before.split(" ")[4])
                if len(point) >= len(best) and (folder + "/").startswith(point.rstrip("/") + "/"):
                    best, kind = point, after.split(" ")[0]        # of two on one place the later one counts
    except (OSError, IndexError):
        return ""
    return kind


def editor():
    """The person's editor, told to leave no trace: no swap, backup, undo or history file, and no settings that bring one back."""
    asked = os.environ.get("SOPS_EDITOR") or os.environ.get("VISUAL") or os.environ.get("EDITOR") or ""
    try:
        words = shlex.split(asked)[:1]
    except ValueError:
        words = []
    for word in words or ["vim", "nano", "vi"]:
        path = shutil.which(word)
        name = os.path.basename(os.path.realpath(path)).split(".")[0] if path else ""
        if name in ("vim", "nvim"):
            quiet = "set nobackup nowritebackup noswapfile noundofile"
            return [path, "-u", "NONE", "-i", "NONE", "-n", "--cmd", "set nomodeline", "--cmd", quiet, "-c", quiet]
        if name == "nano":
            return [path, "--ignorercfiles"]
        if name.split("-")[0] == "emacs":              # Debian has emacs-nox, emacs-gtk ... behind the name
            return [path, "-Q", "-nw", "--eval", "(setq make-backup-files nil auto-save-default nil create-lockfiles nil auto-save-list-file-prefix nil)"]
    raise Stop("%s is no editor that this command can keep from leaving copies: EDITOR=nano, vim, nvim or emacs"
               % (asked or "vim or nano is not here, and $EDITOR names none; that"))


def sops(words, given=None, **more):
    """Run SOPS on something with open text in it. Its own words are never passed on: they may hold a piece of a value."""
    done = subprocess.run([tool("sops")] + words, input=given, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **more)
    if done.returncode:
        raise failed(done.returncode)
    return done.stdout


def failed(code):
    """What we say for an exit code of SOPS, as its own words are kept back."""
    if code == 128:
        return Stop("none of your keys opens %s. Is yours one of those in .sops.yaml? (%s)" % (FILE, key_file()))
    return Stop("SOPS could not do it (exit code %d), nothing was changed" % code)


def is_encrypted(path):
    """What SOPS itself says of the file; needs no key."""
    done = subprocess.run([tool("sops"), "filestatus", "--input-type", "yaml", str(path)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        return not done.returncode and json.loads(done.stdout.decode("utf-8"))["encrypted"] is True
    except (ValueError, KeyError, TypeError):
        return False


def working_tree():
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    done = subprocess.run(["git", "rev-parse", "--show-toplevel"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=clean)
    top = os.fsdecode(done.stdout).rstrip("\n")
    if done.returncode or not top:
        raise Stop("run this in the product's working tree (a git repository)", USE)
    top = Path(top)
    if (top / "deploy").is_symlink() or (top / FILE).is_symlink() or (top / ".sops.yaml").is_symlink():
        raise Stop("deploy, %s and .sops.yaml must not be links" % FILE)
    return top


def rules(top):
    """`.sops.yaml` of a new product: who can read its secrets. One that is there is not touched."""
    path = top / ".sops.yaml"
    if path.exists():
        return path
    if not key_file().exists():
        raise Stop("you have no key yet: ./products.sh key")
    path.write_text("# Who can read the secrets of this product: public keys of age, with a comma between them.\n"
                    "# After a change here: sops updatekeys %s\n"
                    "creation_rules:\n  - path_regex: (^|/)deploy/secrets\\.sops\\.yaml$\n    encrypted_regex: %s\n    age: %s\n"
                    % (FILE, REGEX, ",".join(public_keys(key_file()))), encoding="ascii")
    print("made .sops.yaml: you are the only one who can read the secrets of this product")
    return path


def new_secret(config, product, secret, key, value):
    """The first secret of a product, encrypted: open text goes in through standard input."""
    text = ("apiVersion: v1\nkind: Secret\nmetadata:\n    name: %s\n    namespace: %s\ntype: Opaque\nstringData:\n    \"%s\": %s\n"
            % (secret, product, key, quoted(value)))
    return sops(["--config", str(config), "encrypt", "--filename-override", FILE, "--input-type", "yaml", "--output-type", "yaml",
                 "/dev/stdin"], text.encode("utf-8"), cwd=str(config.parent))


def quoted(value):
    """A text in quotes that JSON and YAML read alike: YAML knows no \\ud83d\\ude00 and takes some characters as line breaks."""
    return re.sub("[\x7f-\x9f\u2028\u2029\ufeff]", lambda found: "\\u%04x" % ord(found.group()), json.dumps(value, ensure_ascii=False))


def one_value():
    if sys.stdin.isatty():
        value = getpass.getpass("the value (not shown): ")
    else:
        try:
            value = sys.stdin.buffer.read(LARGEST + 1).decode("utf-8")
        except UnicodeDecodeError:
            raise Stop("the value is no text (UTF-8)")
        value = value[:-1] if value.endswith("\n") else value
    if not value or "\0" in value or len(value.encode("utf-8", "replace")) > LARGEST // 2:
        raise Stop("the value is empty, too long or no text")
    return value


def secrets(words):
    if len(words) not in (1, 3) or not NAME.fullmatch(words[0]):
        raise Stop("use: products.sh secrets NAME                       opens the secrets in your editor\n"
                   "       products.sh secrets NAME SECRET KEY < VALUE    sets one value, from standard input", USE)
    product = words[0]
    if words[1:] and not (SECRET.fullmatch(words[1]) and words[1] != "db" and KEY.fullmatch(words[2])):
        raise Stop("SECRET is small letters, digits and -, and not db; KEY is letters, digits, _ . and -", USE)
    if not words[1:] and not sys.stdin.isatty():
        raise Stop("the editor needs a terminal. One value: products.sh secrets %s SECRET KEY < VALUE" % product, USE)
    top, memory = working_tree(), in_memory()
    path, before = top / FILE, None
    if path.exists():
        before = path.read_bytes()
        found = check(before, product)
    with tempfile.TemporaryDirectory(prefix="products-", dir=memory) as folder:
        copy = Path(folder) / "secrets.sops.yaml"      # the work is done on a copy: a file of a wrong shape never gets into the tree
        more = {"env": dict(os.environ, TMPDIR=folder), "cwd": folder}
        if words[1:]:
            after = set_value(rules, top, copy, before, found if before else None, words, more)
        else:
            copy.write_bytes(before or new_secret(rules(top), product, "keys", "EXAMPLE", "change-me"))
            after = edit(copy, product, more)
    if after is None or after == before:
        print("nothing was changed")
        return 0
    if (path.read_bytes() if path.exists() else None) != before:
        raise Stop("%s was changed by somebody else meanwhile; do it again" % FILE)
    path.parent.mkdir(exist_ok=True)
    new = path.with_name(".secrets.sops.yaml.new")
    new.write_bytes(after)             # encrypted, and checked
    os.replace(str(new), str(path))
    print("%s is changed. Commit and merge it%s." % (FILE, "" if before else ", with .sops.yaml"))
    return 0


def set_value(make_rules, top, copy, before, found, words, more):
    product, secret, key = words
    if before is None:
        value = one_value()
        after = new_secret(make_rules(top), product, secret, key, value)
    else:
        if found[0][0] != secret:      # `sops set` knows only the first secret of a file
            raise Stop("%s is not the first secret in %s: change it in the editor, products.sh secrets %s" % (secret, FILE, product))
        if key in found[0][1].get("data", ()):
            raise Stop("%s stands under `data`, in base64: change it in the editor, products.sh secrets %s" % (key, product))
        value = one_value()
        copy.write_bytes(before)
        sops(["set", "--value-stdin", str(copy), '["stringData"]["%s"]' % key], quoted(value).encode("utf-8"), **more)
        after = copy.read_bytes()
    check(after, product)
    return after


def sops_edit(copy, more):
    """`sops edit`, without its own words: about a wrong YAML they hold a piece of a value. It waits for Enter then, so ours come at once."""
    with subprocess.Popen([tool("sops"), "edit", str(copy)], stderr=subprocess.PIPE, **more) as process:
        try:
            for line in process.stderr:
                if b"Press enter" in line:
                    print("products: this is not valid YAML, or the part `sops:` was changed. "
                          "Enter opens the editor again, Ctrl+C gives the changes up", file=sys.stderr, flush=True)
            return process.wait()
        except BaseException:
            process.kill()             # as subprocess.run does; else the end of this program would wait for the editor
            raise


def edit(copy, product, more):
    # The editor itself keeps the terminal for its errors: only what SOPS says goes into the pipe.
    words = " ".join(shlex.quote(word) for word in ["/bin/sh", "-c", 'exec "$@" 2>&1', "sh"] + editor())
    more["env"].update(EDITOR=words, SOPS_EDITOR=words)
    changed = False
    while True:
        code = sops_edit(copy, more)
        if code not in (0, 200):       # 200: closed without a change
            raise failed(code)
        changed = changed or code == 0
        if not changed:
            return None
        try:
            check(copy.read_bytes(), product)
            return copy.read_bytes()
        except Stop as stop:
            print("products: %s" % stop, file=sys.stderr)
            if input("Enter opens the editor again, any other answer gives the changes up: "):
                raise Stop("given up, nothing was changed")


def main(words):
    for one in (signal.SIGTERM, signal.SIGHUP):        # so that the folder with open text goes too
        signal.signal(one, lambda number, _: sys.exit(128 + number))
    os.umask(0o022)
    try:
        return {"key": make_key, "secrets": secrets}[words[0]](words[1:])
    except Stop as stop:
        sys.stdout.flush()
        print("products: %s" % stop, file=sys.stderr)
        return stop.code
    except EOFError:
        return 1
    except OSError as error:
        print("products: %s" % error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
