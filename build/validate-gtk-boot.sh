#!/usr/bin/env bash
# Compatibility entry point for validating the production GTK/Wayland boot configuration.
set -Eeuo pipefail
ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT_DIR/build/validate-gtk-candidate.sh" "$@"
