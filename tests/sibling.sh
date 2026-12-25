# Sourced by run_suite.sh and run_linux.sh.
sibling() {     # ccbridge tree, repo name -> that repo beside the tree's MAIN checkout when it exists, else ~/<name>
    local main=$1 common
    if [ -f "$1/.git" ]; then           # a worktree: the main checkout is the parent of git's common folder
        common=$(git -C "$1" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
        [ "$(basename "$common")" = .git ] && main=$(dirname "$common")
    fi
    if [ -d "$(dirname "$main")/$2" ]; then echo "$(dirname "$main")/$2"; else echo "$HOME/$2"; fi
}
