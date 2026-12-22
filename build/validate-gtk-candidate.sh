#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
KS="$ROOT_DIR/kickstart/feclora-live.ks"
UNIT="$ROOT_DIR/src/feclora/data/feclora-gtk.service"
PAM="$ROOT_DIR/src/feclora/data/feclora-wayland.pam"
GUI="$ROOT_DIR/src/feclora/gui_gtk.py"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

for file in "$KS" "$UNIT" "$PAM" "$GUI"; do
  [[ -s "$file" ]] || fail "Required GTK production interface file is missing: $file"
done

for package in weston gtk4 libadwaita python3-gobject python3-cairo; do
  grep -Fxq "$package" "$KS" || fail "Kickstart is missing Fedora package $package."
done
for forbidden in -xorg-x11-server-Xorg -xorg-x11-server-Xwayland -openbox; do
  grep -Fxq -- "$forbidden" "$KS" || fail "Kickstart must explicitly exclude $forbidden."
done
grep -Fxq 'Environment=GDK_BACKEND=wayland' "$UNIT" || fail "GTK must force the native Wayland backend."
grep -Fxq 'Environment=GSK_RENDERER=cairo' "$UNIT" || fail "GTK must use the Cairo GSK renderer."
grep -Fxq 'Environment=LIBSEAT_BACKEND=logind' "$UNIT" || fail "Weston must acquire the DRM seat through logind/libseat."
grep -Fxq 'PAMName=feclora-wayland' "$UNIT" || fail "Weston must open a dedicated logind PAM session."
grep -Fxq 'session    required     pam_systemd.so type=wayland' "$PAM" || fail "The kiosk PAM session must register a Wayland session with systemd-logind."
grep -Fxq 'TTYPath=/dev/tty1' "$UNIT" || fail "Weston must own tty1."
grep -Fq 'os.environ["GDK_BACKEND"] = "wayland"' "$GUI" || fail "GTK must force GDK Wayland."
grep -Fq 'os.environ["GSK_RENDERER"] = "cairo"' "$GUI" || fail "GTK must force the Cairo GSK renderer."
grep -Fq 'os.environ.pop("DISPLAY", None)' "$GUI" || fail "GTK must remove DISPLAY."
grep -Fq 'if not os.environ.get("WAYLAND_DISPLAY")' "$GUI" || fail "GTK must fail closed without WAYLAND_DISPLAY."
# shellcheck disable=SC2016
grep -Fq 'systemctl --root="$TARGET_ROOT" enable feclora-gtk.service feclora-root-terminal.service' "$KS" || fail "GTK and tty2 maintenance must be enabled."
# shellcheck disable=SC2016
grep -Fq 'cp -a "$APP_SOURCE/." "$TARGET_ROOT/usr/share/feclora/python/feclora/"' "$KS" || fail "Kickstart must stage the application source into the Live root."

printf 'GTK native Wayland configuration and Fedora package selection verified.\n'
