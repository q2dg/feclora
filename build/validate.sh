#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
export PYTHONPATH="$ROOT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

for file in \
  build/build-iso.sh build/preflight.sh build/install-host-deps.sh \
  build/check_docs.py build/check_feature_traceability.py build/check_removed_tui.py build/validate-gtk-candidate.sh \
  build/export_gettext_catalogs.py build/compile_translations.py \
  build/verify-iso-text-boot.sh \
  kickstart/feclora-live.ks packages/base.txt packages/build-host.txt \
  requirements-test.txt requirements-gui.txt \
  src/feclora/gui_gtk.py \
  src/feclora/gtk_api.py src/feclora/ui_api.py src/feclora/api.py \
  src/feclora/data/feclora-api src/feclora/data/feclora-gtk.service \
  src/feclora/data/feclora-gtk-ready src/feclora/data/feclora-root-terminal.service \
  src/feclora/data/feclora-local-operation-recovery.service \
  tests/test_gtk_api.py tests/test_gtk_frontend.py tests/test_kiosk_boot.py \
  tests/test_ui_api.py tests/test_ui_catalog.py tests/test_gettext_catalogs.py tests/test_validation_shell.py \
  tests/test_remote_clone_tls.py tests/test_docs_validator.py \
  docs/GTK4-MIGRATION.md docs/FEDORA-45-COMPATIBILITY.md; do
  [[ -s "$file" ]] || fail "Required file is missing or empty: $file"
done

for script in build/*.sh; do
  bash -n "$script"
done
bash build/validate-gtk-candidate.sh
python3 build/check_docs.py
python3 build/check_feature_traceability.py
python3 build/check_removed_tui.py
python3 build/export_gettext_catalogs.py --report --check
command -v msgfmt >/dev/null 2>&1 || fail "msgfmt is required to validate gettext catalogs"
for catalog in po/*.po; do
  msgfmt --check --check-format -o /dev/null "$catalog"
done
python3 build/compile_translations.py --check-only
python3 -m compileall -q src tests build
python3 -m unittest discover -s tests -p 'test_*.py' -v

printf 'Static validation and hardware-independent tests completed. This does not prove that the ISO builds or boots.\n'
