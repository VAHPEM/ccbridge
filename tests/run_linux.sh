#!/bin/bash
# This tree's core tests inside a Kali Linux container, as a normal user with a clean home:
#   tests/run_linux.sh [--platform linux/arm64|linux/amd64] [--memory 1500m] [--cpus 2] [--] [pytest args]
# No pytest args: `tests`. The exit code is pytest's; 2 (and one line) when docker is missing or not running, or on bad
# usage; 125 when docker could not build the image or start the container.
# The container gets a filtered snapshot, read-only, and copies it: tracked and new files as they are now, without
# ignored files, files named like keys / tokens / env files and a run's wiring (ccbridge/harness.py). A file that git
# does not track goes in only with a source file's ending (NEW below; `git add` takes any other in). Plugin checkouts
# (CCBRIDGE_MAST_SRC, CCBRIDGE_TOKAUDIT_SRC, default: beside the main checkout, else in ~) go in the same way, tracked
# files only, when they exist.
# No variable of this shell, no other folder and no network reaches it.
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
TREE=$(dirname "$HERE")
. "$HERE/sibling.sh"
PLATFORM="" MEMORY=1500m CPUS=2

die() { echo "run_linux: $1" >&2; exit "${2:-2}"; }

while [ $# -gt 0 ]; do
    case $1 in
        --platform|--memory|--cpus)
            [ $# -ge 2 ] && [ -n "$2" ] || die "$1 needs a value"
            case $1 in --platform) PLATFORM=$2 ;; --memory) MEMORY=$2 ;; *) CPUS=$2 ;; esac
            shift 2 ;;
        --platform=*) PLATFORM=${1#*=}; shift ;;
        --memory=*) MEMORY=${1#*=}; shift ;;
        --cpus=*) CPUS=${1#*=}; shift ;;
        --) shift; break ;;
        *) break ;;                     # pytest's from here on
    esac
done
if [ -z "$PLATFORM" ]; then
    case $(uname -m) in arm64|aarch64) PLATFORM=linux/arm64 ;; *) PLATFORM=linux/amd64 ;; esac
fi
case $PLATFORM in linux/arm64|linux/amd64) ;; *) die "--platform is linux/arm64 or linux/amd64, not '$PLATFORM'" ;; esac
[ $# -gt 0 ] || set -- tests

# a caller's PATH may be short; docker's own helpers are found through PATH too
export PATH="$PATH:${CCBRIDGE_DOCKER_DIRS-/opt/homebrew/bin:/usr/local/bin}"     # the variable: tests
command -v docker >/dev/null 2>&1 || die "docker not found (PATH, /opt/homebrew/bin, /usr/local/bin)"
docker version --format '{{.Server.Version}}' >/dev/null 2>&1 </dev/null ||
    die "docker is installed, but no daemon answers (start Docker Desktop or \`colima start\`)"

# under the home folder: Colima shares only that with its VM, not macOS's temporary folder
mkdir -p "$HOME/.cache/ccbridge-linux" || die "cannot create $HOME/.cache/ccbridge-linux"
# a run killed hard (SIGKILL, power loss) left its snapshot: gone after a day, so never that of a run in progress
find "$HOME/.cache/ccbridge-linux" -maxdepth 1 -type d -name 'run-*' -mmin +1440 -exec rm -rf {} + 2>/dev/null
STAGE=$(mktemp -d "$HOME/.cache/ccbridge-linux/run-XXXXXX") || die "cannot create a folder for the snapshot"
NAME="ccbridge-linux-$(basename "$STAGE")"
CHILD="" RUN=""
stop() {        # Ctrl-C / a kill: the container does not outlive this script
    trap '' INT TERM HUP
    docker kill "$NAME" >/dev/null 2>&1
    [ -n "$CHILD" ] && kill "$CHILD" 2>/dev/null
    rm -rf "$STAGE"                     # before the wait below: a SIGKILL may follow this signal within a second
    # stopped while docker was still creating it: there was nothing to kill above, and it appears a moment later
    [ -n "$RUN" ] && for _ in 1 2 3 4 5 6; do docker rm -f "$NAME" >/dev/null 2>&1; sleep 0.3; done
    exit 130
}
trap 'rm -rf "$STAGE"' EXIT
trap stop INT TERM HUP

COPY='
import fnmatch, os, shutil, sys
src, dst, kind = sys.argv[1:]
SECRET = ("*.env", "*.env.*", "*.env~", ".envrc*", "*.pem", "*.pem.*", "*.key", "*.p12", "*.pfx", "*.ppk",
          "*.jks", "*.kdbx", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*_ed25519", ".docker", ".kube",
          "hosts.yml", ".pgpass", ".token", "*secret*.json", ".ssh", ".ssh_keys", ".gnupg", ".aws", ".netrc",
          ".npmrc", ".pypirc", ".git-credentials", "credentials*.json", ".credentials*.json", "board.secret")
NEW = (".py", ".js", ".css", ".html", ".md", ".sh", ".toml", ".webmanifest", ".dockerfile", ".gitignore")
for p in filter(None, sys.stdin.buffer.read().split(b"\0")):
    p = os.fsdecode(p)
    a, b = os.path.join(src, p), os.path.join(dst, p)
    if any(fnmatch.fnmatch(part.lower(), s) for part in p.split("/") for s in SECRET):
        print("run_linux: left out (looks like a secret): " + p, file=sys.stderr)
    elif kind == "new" and not p.lower().endswith(NEW):
        print("run_linux: left out (new and not a source file; git add takes it in): " + p, file=sys.stderr)
    elif os.path.islink(a) or os.path.isfile(a):        # else: deleted in the tree, or a nested repository
        os.makedirs(os.path.dirname(b), exist_ok=True)
        shutil.copy2(a, b, follow_symlinks=False)
'
copy() {        # checkout, folder in the stage, tracked|new, git ls-files options
    local src=$1 dst=$2 kind=$3
    shift 3
    (set -o pipefail
     git -C "$src" ls-files -z "$@" | (cd "$src" && python3 -I "$TREE/ccbridge/harness.py" paths) |
         python3 -I -c "$COPY" "$src" "$dst" "$kind")
}
mkdir "$STAGE/ccbridge" && copy "$TREE" "$STAGE/ccbridge" tracked -c &&
    copy "$TREE" "$STAGE/ccbridge" new -o --exclude-standard || die "could not copy the files of $TREE (a git checkout?)"
for plugin in mast tokaudit; do
    case $plugin in
        mast) dir=${CCBRIDGE_MAST_SRC:-$(sibling "$TREE" ccbridge-mast)} ;;
        *) dir=${CCBRIDGE_TOKAUDIT_SRC:-$(sibling "$TREE" ccbridge-tokaudit)} ;;
    esac
    if [ -d "$dir" ]; then
        mkdir "$STAGE/ccbridge-$plugin" && copy "$dir" "$STAGE/ccbridge-$plugin" tracked -c || die "could not copy the files of $dir"
    else
        echo "run_linux: no ccbridge-$plugin checkout at $dir: the tests that need it will fail" >&2
    fi
done
chmod -R a+rX "$STAGE"                  # the container's user has another uid

IMAGE="ccbridge-test-kali:${PLATFORM#linux/}"
docker build --platform "$PLATFORM" -t "$IMAGE" - < "$HERE/run_linux.Dockerfile" >&2 & CHILD=$!
wait "$CHILD" || die "docker could not build $IMAGE (its output is above)" 125

INSIDE='
set -e
mkdir "$HOME/src"
cp -R /src/. "$HOME/src/"
chmod -R u+w "$HOME/src"
git config --global user.name tester
git config --global user.email tester@localhost
git config --global init.defaultBranch main
for d in "$HOME"/src/*/; do
    git -C "$d" init -q
    git -C "$d" add -A
    git -C "$d" commit -q -m snapshot
done
export CCBRIDGE_MAST_SRC="$HOME/src/ccbridge-mast" CCBRIDGE_TOKAUDIT_SRC="$HOME/src/ccbridge-tokaudit"
cd "$HOME/src/ccbridge"
exec python3 -m pytest -q -p no:cacheprovider "$@"
'
# --add-host: ccbridge's "is the network up" (a DNS lookup) answers yes at once, as on a real machine; without it the
# `recover` process of every board a test starts waits 10 minutes, and they fill the memory. Nothing listens there.
RUN=1
# --init: an ended orphan is reaped, as on a real machine; swap = memory: the cap is the whole cap
docker run --rm --init --name "$NAME" --platform "$PLATFORM" --memory "$MEMORY" --memory-swap "$MEMORY" \
    --cpus "$CPUS" --network none --add-host api.anthropic.com:127.0.0.1 --security-opt no-new-privileges \
    --mount "type=bind,source=$STAGE,target=/src,readonly" \
    "$IMAGE" /bin/bash -c "$INSIDE" run_linux "$@" & CHILD=$!
wait "$CHILD"
rc=$?
[ "$rc" -eq 137 ] && echo "run_linux: the container was killed (out of its $MEMORY memory? --memory raises it)" >&2
exit "$rc"
