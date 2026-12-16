#!/bin/sh
# Paired setup-host and runtime overlays for the public psxrecomp pin.
set -eu

fail() {
    printf '%s\n' "setup-host overlay: $*" >&2
    exit 1
}

mode=apply
case "${1:-}" in
    --ensure) mode=ensure; shift ;;
    --check-applied) mode=check; shift ;;
esac
[ "$#" -eq 1 ] && [ -n "$1" ] ||
    fail "usage: $0 [--ensure|--check-applied] <psxrecomp checkout or source copy>"

# Quote and canonicalize both paths; prevent CDPATH from printing a path.
CDPATH=
script_dir=$(cd -P -- "$(dirname -- "$0")" && pwd -P) || fail "cannot locate the patch"
case "$1" in
    /*) target=$1 ;;
    *) target=./$1 ;;
esac
checkout=$(cd -P -- "$target" && pwd -P) || fail "not a directory: $target"
host_patch=$script_dir/setup-host-compat.patch
runtime_patch=$script_dir/runtime-compat.patch
host=host/psxrecomp_codegen_host.c
runtime=runtime/src/main.cpp
pin=219a3627f817c5ad60b852d368c1bebc4f584b71
# Use git hash-object --no-filters on exact pre/post sources and patches.
host_before=b24d28a868cfe6472efa261f423d05f03fb177df
host_after=3fadee504d6984207acfd620224d368a2fb07972
host_patch_blob=0b5fd2ae7c7951ed72e4dbdd404108dcc1d08471
runtime_before=06e51f4ffcb1339e84a89e4e6b8107bfe71a8e08
runtime_after=fb44ec10fdc8d8066298e04e39f4489d5fc1f2ba
runtime_patch_blob=db4a9cf2f1b25a82fe39a2ddd9e561d7c15f4713

# Do not let inherited Git state redirect the explicit target to another tree.
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_PREFIX
export GIT_OPTIONAL_LOCKS=0
[ ! -L "$checkout/host" ] && [ ! -L "$checkout/runtime" ] &&
    [ ! -L "$checkout/runtime/src" ] || fail "symlinked source directory"
for file in "$checkout/$host" "$checkout/$runtime" "$host_patch" "$runtime_patch"; do
    [ -f "$file" ] && [ ! -L "$file" ] || fail "missing or symlinked file: $file"
done
expected_status=

if [ -e "$checkout/.git" ] || [ -L "$checkout/.git" ]; then
    root=$(git -C "$checkout" rev-parse --show-toplevel) || fail "invalid Git checkout"
    [ "$root" = "$checkout" ] || fail "target must be the root of its Git checkout"
    revision=$(git -C "$checkout" rev-parse HEAD) || fail "cannot read checkout HEAD"
    [ "$revision" = "$pin" ] || fail "expected psxrecomp $pin, got $revision"
    status=$(git -C "$checkout" status --porcelain --untracked-files=normal \
                 --ignore-submodules=none) || fail "cannot check checkout cleanliness"
    expected_status=$(printf ' M %s\n M %s' "$host" "$runtime")
else
    status=
    # git apply supports source archives. Disable discovery of any enclosing
    # repo, whose path prefix could otherwise cause git apply to skip hunks.
    GIT_CEILING_DIRECTORIES=$(dirname -- "$checkout")
    export GIT_CEILING_DIRECTORIES
    if git -C "$checkout" rev-parse --git-dir >/dev/null 2>&1; then
        fail "the source copy unexpectedly resolves inside a Git checkout"
    fi
fi

fingerprint() {
    git -C "$checkout" hash-object --no-filters -- "$1" || fail "cannot fingerprint $1"
}
[ "$(fingerprint "$host_patch")" = "$host_patch_blob" ] &&
    [ "$(fingerprint "$runtime_patch")" = "$runtime_patch_blob" ] ||
    fail "patch does not match the complete overlay"

host_hash=$(fingerprint "$checkout/$host")
runtime_hash=$(fingerprint "$checkout/$runtime")
if [ "$mode" != apply ] && [ "$host_hash" = "$host_after" ] &&
    [ "$runtime_hash" = "$runtime_after" ] && [ "$status" = "$expected_status" ]; then
    exit 0
fi
[ "$mode" != check ] || fail "expected both exact patched sources"
[ -z "$status" ] || fail "target is not clean; use a fresh source copy"
[ "$host_hash" = "$host_before" ] && [ "$runtime_hash" = "$runtime_before" ] ||
    fail "sources do not match the pinned preimages (modified or already patched)"

# No three-way merge, rejects, index changes, or rollback/reset of local work.
# Preflight both pinned diffs together before modifying either source file.
git -C "$checkout" apply --check --whitespace=error "$host_patch" "$runtime_patch"
git -C "$checkout" apply --whitespace=error "$host_patch" "$runtime_patch"
