#!/bin/sh
# One-shot overlay for a clean, pinned psxrecomp checkout or staged source copy.
set -eu

fail() {
    printf '%s\n' "setup-host overlay: $*" >&2
    exit 1
}

[ "$#" -eq 1 ] && [ -n "$1" ] || fail "usage: $0 <psxrecomp checkout or source copy>"

# Quote and canonicalize both paths; prevent CDPATH from printing a path.
CDPATH=
script_dir=$(cd -P -- "$(dirname -- "$0")" && pwd -P) || fail "cannot locate the patch"
case "$1" in
    /*) target=$1 ;;
    *) target=./$1 ;;
esac
checkout=$(cd -P -- "$target" && pwd -P) || fail "not a directory: $target"
patch=$script_dir/setup-host-compat.patch
source=host/psxrecomp_codegen_host.c
pin=219a3627f817c5ad60b852d368c1bebc4f584b71
preimage=b24d28a868cfe6472efa261f423d05f03fb177df
# Update this with git hash-object --no-filters after changing the patch.
patch_blob=0b5fd2ae7c7951ed72e4dbdd404108dcc1d08471

# Do not let inherited Git state redirect the explicit target to another tree.
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_PREFIX
export GIT_OPTIONAL_LOCKS=0
[ -f "$patch" ] || fail "patch is missing: $patch"
[ ! -L "$checkout/host" ] && [ ! -L "$checkout/$source" ] &&
    [ -f "$checkout/$source" ] || fail "missing or symlinked host source: $checkout/$source"

if [ -e "$checkout/.git" ] || [ -L "$checkout/.git" ]; then
    root=$(git -C "$checkout" rev-parse --show-toplevel) || fail "invalid Git checkout"
    [ "$root" = "$checkout" ] || fail "target must be the root of its Git checkout"
    revision=$(git -C "$checkout" rev-parse HEAD) || fail "cannot read checkout HEAD"
    [ "$revision" = "$pin" ] || fail "expected psxrecomp $pin, got $revision"
    status=$(git -C "$checkout" status --porcelain --untracked-files=normal \
                 --ignore-submodules=none) || fail "cannot check checkout cleanliness"
    [ -z "$status" ] || fail "target is not clean; use a fresh source copy"
else
    # git apply supports source archives. Disable discovery of any enclosing
    # repo, whose path prefix could otherwise cause git apply to skip hunks.
    GIT_CEILING_DIRECTORIES=$(dirname -- "$checkout")
    export GIT_CEILING_DIRECTORIES
    if git -C "$checkout" rev-parse --git-dir >/dev/null 2>&1; then
        fail "the source copy unexpectedly resolves inside a Git checkout"
    fi
fi

hash=$(git -C "$checkout" hash-object --no-filters -- "$checkout/$source") ||
    fail "cannot fingerprint host source"
[ "$hash" = "$preimage" ] ||
    fail "host source does not match the pinned preimage (modified or already patched)"

patch_hash=$(git -C "$checkout" hash-object --no-filters -- "$patch") ||
    fail "cannot fingerprint patch"
[ "$patch_hash" = "$patch_blob" ] || fail "patch does not match the complete overlay"

# No three-way merge, rejects, or index changes. git apply applies all hunks
# together or refuses them; the preflight also catches malformed patch files.
git -C "$checkout" apply --check --whitespace=error "$patch"
git -C "$checkout" apply --whitespace=error "$patch"
