#!/usr/bin/env bash
# Build the provenance-checked macOS setup-host release ZIP from a clean checkout.
#
# Usage: scripts/build_macos_release.sh [version] [output-dir]
#   version     Release version, e.g. 0.7.1-macos.2 (default: VERSION file).
#   output-dir  Where to write br2-<version>-macos-arm64.zip (default: dist).
# Requires macOS, Xcode Command Line Tools, CMake, Ninja, Python 3 and the
# initialized pinned submodules. Run from a clean tracked checkout.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "error: scripts/build_macos_release.sh requires macOS" >&2
    exit 2
fi
if [[ $# -gt 2 ]]; then
    echo "usage: $0 [version] [output-dir]" >&2
    exit 2
fi
RAW_VERSION="${1:-${RELEASE_VERSION:-$(<VERSION)}}"
OUT_DIR="${2:-dist}"
VER="$(python3 scripts/package_macos_setup_release.py --normalize-version "$RAW_VERSION")"

if [[ -n "$(git status --porcelain --untracked-files=no --ignore-submodules=dirty)" ]]; then
    echo "error: commit tracked changes before building a release ZIP" >&2
    exit 1
fi
if [[ -e generated || -e psxrecomp/generated ]]; then
    echo "error: generated game/BIOS sources are present; use a fresh checkout for release packaging" >&2
    exit 1
fi
for tool in cmake ninja python3; do
    command -v "$tool" >/dev/null || { echo "error: required tool not found: $tool" >&2; exit 1; }
done
for file in psxrecomp/runtime/runtime.cmake psxrecomp/lib/recomp-net/CMakeLists.txt \
            psxrecomp/lib/retcomm-rbengine/CMakeLists.txt recomp-ui/recomp_ui.cmake; do
    if [[ ! -f "$file" ]]; then
        echo "error: missing required submodule file: $file (run git submodule update --init --recursive)" >&2
        exit 1
    fi
done
pins="$(git submodule status --recursive)"
while IFS= read -r pin; do
    case "$pin" in
        -*|+*|U*)
            echo "error: submodule is uninitialized, off its pin, or conflicted: $pin" >&2
            exit 1
            ;;
    esac
done <<< "$pins"

sh scripts/macos/apply-setup-host-overlay.sh --ensure psxrecomp

JOBS="${BR2_RELEASE_JOBS:-$(sysctl -n hw.ncpu 2>/dev/null || echo 4)}"
BUILD_DIR="${BR2_RELEASE_BUILD_DIR:-build-ci}"
EMITTERS_DIR="${BR2_RELEASE_EMITTERS_DIR:-build-recompiler}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/br2-release-script.XXXXXX")"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

PYTHONDONTWRITEBYTECODE=1 python3 tests/macos/test_setup_host_overlay.py
clang++ -std=c++17 -Wall -Wextra -Werror tests/macos/test_hid_rumble.cpp \
    -framework IOKit -framework CoreFoundation -o "$WORK/test_hid_rumble"
"$WORK/test_hid_rumble"
status=0
"$WORK/test_hid_rumble" early-exit || status=$?
if [[ "$status" -ne 42 ]]; then
    echo "error: HID early-exit regression fixture exited $status, expected 42" >&2
    exit 1
fi

echo "==> building recompiler emitters ($EMITTERS_DIR)"
bash psxrecomp/tools/ci/build_emitters.sh --framework psxrecomp --build-dir "$EMITTERS_DIR" --jobs "$JOBS"

echo "==> configuring and building USA setup host ($VER)"
cmake -S . -B "$BUILD_DIR" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DPSXRECOMP_FORCE_SETUP_HOST=ON \
    -DPSXRECOMP_ALLOW_NO_BIOS=ON \
    -DPSX_SETUP_WIZARD=ON \
    -DBR2_SETUP_RELEASE_PROVENANCE=ON \
    -DCMAKE_OSX_ARCHITECTURES=arm64 \
    -DCMAKE_OSX_DEPLOYMENT_TARGET=12.0 \
    -DPSX_STATIC_RUNTIME=ON \
    -DCMAKE_DISABLE_FIND_PACKAGE_ZLIB=ON \
    -DCMAKE_DISABLE_FIND_PACKAGE_Freetype=ON \
    -DCMAKE_DISABLE_FIND_PACKAGE_PkgConfig=ON \
    -DPSX_GAME_VERSION="$VER" \
    -DCMAKE_DISABLE_FIND_PACKAGE_SDL3=ON \
    -DPSX_SDL3_FETCH=ON
cmake --build "$BUILD_DIR" --target psx-runtime-us -j "$JOBS"

set +e
"$BUILD_DIR/BloodyRoar2_Recompiled_USA" --headless > "$WORK/headless.log" 2>&1
status=$?
set -e
if [[ "$status" -ne 1 ]] || ! grep -Fq 'This executable is the first-run setup host' "$WORK/headless.log"; then
    echo "error: expected the BIOS-free setup-host notice and exit 1; got exit $status" >&2
    sed -n '1,30p' "$WORK/headless.log" >&2
    exit 1
fi

echo "==> packaging $VER setup ZIP"
RELEASE_VERSION="$VER" bash scripts/package_macos_setup_release.sh "$BUILD_DIR" "$EMITTERS_DIR" "$OUT_DIR"
ZIP="$OUT_DIR/br2-$VER-macos-arm64.zip"
if [[ ! -f "$ZIP" ]]; then
    echo "error: packager did not create $ZIP" >&2
    exit 1
fi
shasum -a 256 "$ZIP"
