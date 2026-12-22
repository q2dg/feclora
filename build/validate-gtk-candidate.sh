#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
KS="$ROOT_DIR/kickstart/feclora-live.ks"
BASE="$ROOT_DIR/packages/base.txt"
CANDIDATE="$ROOT_DIR/packages/wayland-candidate-runtime.txt"
UNIT="$ROOT_DIR/src/feclora/data/feclora-gtk.service"
PAM="$ROOT_DIR/src/feclora/data/feclora-wayland.pam"
GUI="$ROOT_DIR/src/feclora/gui_gtk.py"
PATCHER="$ROOT_DIR/build/patch-fedora-wayland-spec.py"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

for file in "$KS" "$BASE" "$CANDIDATE" "$UNIT" "$PAM" "$GUI" "$PATCHER" "$ROOT_DIR/build/verify-wayland-rpms.sh"; do
  [[ -s "$file" ]] || fail "Required GTK production interface file is missing: $file"
done

grep -Fxq 'python3-gobject' "$CANDIDATE" || fail "GTK candidate must use Fedora's system PyGObject package."
grep -Fxq 'python3-cairo' "$CANDIDATE" || fail "GTK candidate must use Fedora's system Cairo bindings."
for forbidden in -xorg-x11-server-Xorg -xorg-x11-server-Xwayland -openbox; do
  grep -Fxq -- "$forbidden" "$KS" || fail "Kickstart must explicitly exclude $forbidden."
done
for package in cairo cairo-gobject weston weston-libs gtk4 libadwaita; do
  grep -Fxq "$package" "$CANDIDATE" || fail "GTK runtime manifest is missing custom RPM package $package."
done
grep -Fxq 'Environment=GDK_BACKEND=wayland' "$UNIT" || fail "GTK must force the native Wayland backend."
grep -Fxq 'Environment=GSK_RENDERER=cairo' "$UNIT" || fail "GTK must use the Cairo renderer without GL/Vulkan runtime dependencies."
grep -Fxq 'Environment=GDK_DISABLE=gl,egl,glx,vulkan,dmabuf' "$UNIT" || fail "GTK must disable GL, EGL, GLX, Vulkan and dmabuf paths."
grep -Fxq 'Environment=LIBSEAT_BACKEND=logind' "$UNIT" || fail "Weston must acquire the DRM seat through logind/libseat."
grep -Fxq 'PAMName=feclora-wayland' "$UNIT" || fail "Weston must open a dedicated logind PAM session."
grep -Fxq 'session    required     pam_systemd.so type=wayland' "$PAM" || fail "The kiosk PAM session must register a Wayland session with systemd-logind."
grep -Fxq 'TTYPath=/dev/tty1' "$UNIT" || fail "Weston must own tty1."
PAM_INSTALL_CHECK="install -m 0644 \"\$TARGET_ROOT/usr/share/feclora/python/feclora/data/feclora-wayland.pam\" \"\$TARGET_ROOT/etc/pam.d/feclora-wayland\""
grep -Fq "$PAM_INSTALL_CHECK" "$KS" || fail "The dedicated Wayland PAM service must be installed into the target root."
grep -Fq '"-Drenderer-gl=false"' "$PATCHER" || fail "Weston GL renderer must be disabled to avoid Mesa X11 dependencies."
grep -Fq '"-Dxwayland=false"' "$PATCHER" || fail "Weston XWayland support must be disabled at build time."
grep -Fq '"-Dbackend-x11=false"' "$PATCHER" || fail "Weston X11 backend must be disabled at build time."
grep -Fq '"-Dbackend-drm=true"' "$PATCHER" || fail "Weston DRM/KMS backend must remain enabled."
grep -Fq '"-Dshell-kiosk=true"' "$PATCHER" || fail "Weston kiosk-shell must remain enabled."
grep -Fq '"-Dsystemd=true"' "$PATCHER" || fail "Weston systemd/logind integration must remain enabled."
grep -Fq '"-Dx11-backend=false"' "$PATCHER" || fail "GTK GDK X11 backend must be disabled."
grep -Fq '"-Dwayland-backend=true"' "$PATCHER" || fail "GTK GDK Wayland backend must remain enabled."
grep -Fq '"-Dxlib=disabled"' "$PATCHER" || fail "Cairo Xlib surfaces must be disabled."
grep -Fq '"-Dxcb=disabled"' "$PATCHER" || fail "Cairo XCB surfaces must be disabled."
grep -Fq '"-Dxlib-xcb=disabled"' "$PATCHER" || fail "Cairo Xlib-XCB surfaces must be disabled."
grep -Fq '"-Drenderer-vulkan=false"' "$PATCHER" || fail "Weston Vulkan renderer must be disabled in the software-only kiosk."
grep -Fq '"-Dvulkan=disabled"' "$PATCHER" || fail "GTK Vulkan support must be disabled."
grep -Fxq 'UnsetEnvironment=DISPLAY XAUTHORITY WAYLAND_DISPLAY' "$UNIT" || fail "GTK service must clear inherited X11 and stale Wayland display variables before Weston starts."
grep -Fq 'ExecStart=/usr/bin/weston --no-config -B drm --renderer=pixman --shell=kiosk-shell.so --idle-time=0 -- /usr/bin/python3 -m feclora.gui_gtk' "$UNIT" || fail "Candidate must use Weston DRM/KMS kiosk-shell and --no-config."
if grep -q -- '--xwayland' "$UNIT"; then fail "Weston must not offer XWayland."; fi
grep -Fq 'os.environ["GDK_BACKEND"] = "wayland"' "$GUI" || fail "GTK must force GDK Wayland."
grep -Fq 'os.environ["GSK_RENDERER"] = "cairo"' "$GUI" || fail "GTK must force the Cairo GSK renderer."
grep -Fq 'os.environ["GDK_DISABLE"] = "gl,egl,glx,vulkan,dmabuf"' "$GUI" || fail "GTK must disable GL, EGL, GLX, Vulkan and dmabuf."
grep -Fq 'os.environ.pop("DISPLAY", None)' "$GUI" || fail "GTK must remove DISPLAY."
grep -Fq 'os.environ.pop("XAUTHORITY", None)' "$GUI" || fail "GTK must remove XAUTHORITY."
grep -Fq 'X11_SPEC_DEPENDENCY_TOKEN_RE' "$PATCHER" || fail "Fedora source specs must be stripped of X11-only RPM dependencies."
grep -Fq 'X11_SPEC_FILE_RE' "$PATCHER" || fail "Fedora source specs must be stripped of X11-only packaged files."
grep -Fq 'libGL\.so' "$ROOT_DIR/build/verify-wayland-rpms.sh" || fail "The RPM audit must reject the GLX client library."
grep -Fq 'libglvnd-glx' "$ROOT_DIR/build/verify-wayland-rpms.sh" || fail "The RPM audit must reject the GLX dispatch package."
grep -Fq 'mesa-libGL' "$ROOT_DIR/build/verify-wayland-rpms.sh" || fail "The RPM audit must reject Mesa GLX packages."
grep -Fq 'mesa-dri-drivers' "$ROOT_DIR/build/verify-wayland-rpms.sh" || fail "The RPM audit must reject Mesa DRI packages."
grep -Fq 'mesa-libEGL' "$ROOT_DIR/build/verify-wayland-rpms.sh" || fail "The RPM audit must reject Mesa EGL packages."
grep -Fq 'if not os.environ.get("WAYLAND_DISPLAY")' "$GUI" || fail "GTK must fail closed without WAYLAND_DISPLAY."
# shellcheck disable=SC2016
grep -Fq 'systemctl --root="$TARGET_ROOT" enable feclora-gtk.service feclora-root-terminal.service' "$KS" || fail "GTK and tty2 maintenance must be enabled."
DNF_INSTALL_CHECK="dnf --installroot=\"\$TARGET_ROOT\" --releasever=45"
grep -Fq "$DNF_INSTALL_CHECK" "$KS" || fail "The Live image must install the audited custom RPMs and system PyGObject bindings."
grep -Fq 'python3-gobject python3-cairo' "$KS" || fail "The GTK runtime must install Fedora's system PyGObject/Cairo bindings."
grep -Fq 'FECLORA_WAYLAND_RPM_DIR' "$ROOT_DIR/build/build-iso.sh" || fail "The ISO builder must consume the audited RPM output directory."

printf 'GTK production boot configuration and audited RPM integration verified.\\n'
