#!/usr/bin/env bash
# Thin wrapper around the shared psxrecomp setup-host packager.
# Autofilled by tools/new_project_layout/setup_project.{sh,ps1}.
#
# Usage:
#   scripts/package_setup_release.sh <build-dir> <artifact-tag> [recompiler-build-dir]
#
# Writes: dist/br2-<VERSION>-<artifact-tag>.zip
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD_DIR="${1:-}"
ARTIFACT_TAG="${2:-}"
RECOMPILER_BUILD="${3:-build-recompiler}"

if [[ -z "${BUILD_DIR}" || -z "${ARTIFACT_TAG}" ]]; then
  echo "usage: $0 <build-dir> <artifact-tag> [recompiler-build-dir]" >&2
  exit 2
fi

# macOS requires a bundle and a patched host source; the shared packager only
# produces a bare binary and destructively replaces its stage. Use the isolated
# macOS packager instead.
if [[ "${ARTIFACT_TAG}" == "macos-arm64" ]]; then
  exec bash "${ROOT}/scripts/package_macos_setup_release.sh" "${BUILD_DIR}" "${RECOMPILER_BUILD}"
fi

# The upstream packager deletes these paths and rewrites VERSION. Refuse
# collisions before invoking it, and reject path-bearing artifact/version input.
[[ "${ARTIFACT_TAG}" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ ]] || {
  echo "error: invalid artifact tag" >&2; exit 1;
}
VERSION_VALUE="${RELEASE_VERSION:-${BPE_RELEASE_VERSION:-$(tr -d '[:space:]' < "${ROOT}/VERSION")}}"
VERSION_VALUE="${VERSION_VALUE#v}"
[[ "${VERSION_VALUE}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.+-][A-Za-z0-9.+-]+)?$ ]] || {
  echo "error: invalid release version" >&2; exit 1;
}
if [[ -L "${ROOT}/dist" ]]; then
  echo "error: refusing a symlinked dist directory" >&2
  exit 1
fi
for target in "${ROOT}/dist/stage-setup-${ARTIFACT_TAG}" \
              "${ROOT}/dist/br2-${VERSION_VALUE}-${ARTIFACT_TAG}.zip"; do
  if [[ -e "${target}" || -L "${target}" ]]; then
    echo "error: output already exists: ${target}" >&2
    exit 1
  fi
done

PACKAGER="${ROOT}/psxrecomp/tools/package_setup_host.sh"
if [[ ! -f "${PACKAGER}" ]]; then
  echo "error: missing ${PACKAGER} (psxrecomp submodule)" >&2
  exit 1
fi

EXTRA_PROJECT=()
if [[ -f "${ROOT}/catalog_identity.json" ]]; then
  EXTRA_PROJECT+=(--project-file catalog_identity.json)
fi
if [[ -f "${ROOT}/framework_pins.txt" ]]; then
  EXTRA_PROJECT+=(--project-file framework_pins.txt)
fi
if [[ -f "${ROOT}/game_options.toml" ]]; then
  EXTRA_PROJECT+=(--project-file game_options.toml)
fi

cd "${ROOT}"
exec bash "${PACKAGER}" \
  --root "${ROOT}" \
  --build-dir "${BUILD_DIR}" \
  --artifact "${ARTIFACT_TAG}" \
  --zip-prefix br2 \
  --exe-name BloodyRoar2_Recompiled \
  --display-name "Bloody Roar II Recompiled" \
  --recompiler-build "${RECOMPILER_BUILD}" \
  --version-env RELEASE_VERSION \
  --disc-hint "your legally owned Bloody Roar II disc" \
  --project-file CMakeLists.txt \
  --project-file game.toml \
  --project-file game_us.toml \
  --project-file VERSION \
  --project-file codegen_setup.c \
  --project-file codegen_setup.h \
  --project-file codegen_setup_us.c \
  --project-file codegen_setup_japan.c \
  --project-file game_japan.toml \
  --project-file catalog_identity_japan.json \
  --project-file assets/psxrecomp.ico \
  --project-file assets/psxrecomp.png \
  --project-file LICENSE \
  --project-file psx_symbols.h \
  --project-file symbols.toml \
  --project-file README.md \
  --project-dir seeds \
  --project-dir src \
  --project-dir mods \
  "${EXTRA_PROJECT[@]}"
