#!/usr/bin/env bash
# Package a forced setup host; see --help. Never stages into an existing dist tree.
set -euo pipefail
exec python3 "$(dirname "$0")/package_macos_setup_release.py" "$@"
