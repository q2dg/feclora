#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
KS_FILE="${FECLORA_KS:-${ROOT_DIR}/kickstart/feclora-live.ks}"
RESULT_DIR="${FECLORA_RESULT_DIR:-${ROOT_DIR}/out/iso}"
WAYLAND_RPM_DIR="${FECLORA_WAYLAND_RPM_DIR:-${ROOT_DIR}/out/wayland-rpms}"
INSTALL_ISO="${FEDORA_INSTALL_ISO:-}"
RELEASEVER="${FECLORA_RELEASEVER:-45}"
BUILD_RAM="${FECLORA_BUILD_RAM:-}"
BUILD_VCPUS="${FECLORA_BUILD_VCPUS:-}"
BUILD_PROXY="${FECLORA_BUILD_PROXY:-}"
SELINUX_PERMISSIVE="${FECLORA_SELINUX_PERMISSIVE:-1}"

usage() {
  cat <<'EOF'
Usage:
  FEDORA_INSTALL_ISO=/path/to/Fedora-45-x86_64-DVD.iso ./build/build-iso.sh

Environment:
  FEDORA_INSTALL_ISO  Fedora 45 x86_64 DVD installation ISO (required).
  FECLORA_KS          Kickstart file (default: kickstart/feclora-live.ks).
  FECLORA_RESULT_DIR  ISO output directory (default: out/iso/).
  FECLORA_WAYLAND_RPM_DIR  Directory containing the six audited custom runtime RPMs (default: out/wayland-rpms/).
  FECLORA_RELEASEVER  Fedora release version (default: 45).
  FECLORA_BUILD_RAM   QEMU installer RAM in MiB (default: 50% of host RAM, min 4096, max 16384).
  FECLORA_BUILD_VCPUS QEMU virtual CPUs (default: host CPUs, min 1, max 8).
  FECLORA_BUILD_PROXY Optional HTTP proxy for Fedora package downloads (also cacheable).
  FECLORA_SELINUX_PERMISSIVE=0 Boot the Live ISO in enforcing mode (default: permissive).

Run on a Fedora 45 x86_64 build host. Install lorax, lorax-lmc-virt,
qemu-kvm and the other build dependencies first. The build requires root.
The build uses QEMU virtualization; it deliberately does not use --no-virt.
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

[[ "$SELINUX_PERMISSIVE" == 0 || "$SELINUX_PERMISSIVE" == 1 ]] || {
  echo "FECLORA_SELINUX_PERMISSIVE must be 0 or 1." >&2
  exit 2
}
if [[ -z "${INSTALL_ISO}" || ! -f "${INSTALL_ISO}" ]]; then
  echo "FEDORA_INSTALL_ISO must point to an existing Fedora DVD ISO." >&2
  usage >&2
  exit 2
fi
[[ -f "${KS_FILE}" ]] || { echo "Kickstart file not found: ${KS_FILE}" >&2; exit 2; }
[[ "$(uname -m)" == "x86_64" ]] || { echo "This initial build target is x86_64; host is $(uname -m)." >&2; exit 2; }
[[ "${EUID}" -eq 0 ]] || { echo "Run as root (for example: sudo -E $0)." >&2; exit 2; }

for cmd in livemedia-creator mkksiso qemu-system-x86_64 sha256sum xorriso lsinitrd rpm; do
  command -v "${cmd}" >/dev/null 2>&1 || { echo "Required command not found: ${cmd}. Install the build dependencies first." >&2; exit 127; }
done

RESULT_DIR="$(realpath -m -- "${RESULT_DIR}")"
if [[ -e "${RESULT_DIR}" ]]; then
  echo "Output directory already exists: ${RESULT_DIR}" >&2
  echo "Move it aside or run 'make clean' before building again." >&2
  exit 1
fi

SECONDS=0
echo "[1/3] Checking build host..."
bash "${ROOT_DIR}/build/preflight.sh"

# Scale QEMU resources to the build host, while retaining conservative bounds.
HOST_CPUS="$(nproc)"
if [[ -z "${BUILD_VCPUS}" ]]; then
  BUILD_VCPUS="${HOST_CPUS}"
  (( BUILD_VCPUS > 8 )) && BUILD_VCPUS=8
  (( BUILD_VCPUS < 1 )) && BUILD_VCPUS=1
fi
if [[ -z "${BUILD_RAM}" ]]; then
  HOST_RAM_MIB="$(awk '/MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)"
  BUILD_RAM=$((HOST_RAM_MIB / 2))
  (( BUILD_RAM > 16384 )) && BUILD_RAM=16384
  (( BUILD_RAM < 4096 )) && BUILD_RAM=4096
fi
[[ "${BUILD_VCPUS}" =~ ^[1-9][0-9]*$ ]] || { echo "FECLORA_BUILD_VCPUS must be a positive integer." >&2; exit 2; }
[[ "${BUILD_RAM}" =~ ^[1-9][0-9]*$ ]] || { echo "FECLORA_BUILD_RAM must be a positive integer (MiB)." >&2; exit 2; }
mkdir -p "$(dirname -- "${RESULT_DIR}")"
WORK_DIR="$(mktemp -d "$(dirname -- "${RESULT_DIR}")/.feclora-build.XXXXXX")"
trap 'rm -rf -- "${WORK_DIR}"' EXIT

echo "[2/3] Preparing augmented installer ISO..."
APP_STAGE="${WORK_DIR}/feclora-app"
AUGMENTED_ISO="${WORK_DIR}/feclora-installer.iso"
mkdir -p "${APP_STAGE}/src" "${APP_STAGE}/rpms"

# GTK is the only supported kiosk. Refuse to build an image without the six
# audited custom runtime RPMs; never fall back to stock Fedora graphics RPMs.
for package in cairo cairo-gobject weston weston-libs gtk4 libadwaita; do
  matches=()
  while IFS= read -r candidate; do
    [[ "$(rpm -qp --qf "%{NAME}" "$candidate" 2>/dev/null || true)" == "$package" ]] && matches+=("$candidate")
  done < <(find "$WAYLAND_RPM_DIR" -maxdepth 1 -type f -name "*.rpm" ! -name "*.src.rpm" -print 2>/dev/null)
  if [[ "${#matches[@]}" -ne 1 ]]; then
    echo "Expected exactly one audited $package RPM in $WAYLAND_RPM_DIR; found ${#matches[@]}." >&2
    echo "Run make wayland-rpms on Fedora 45 before building the Live ISO." >&2
    exit 1
  fi
  cp "${matches[0]}" "${APP_STAGE}/rpms/"
done

# Lorax builds the ISO boot menus from its own templates, independently of
# /etc/default/grub in the installed Live filesystem. Remove inherited splash
# and quiet arguments and boot the first text-console entry immediately.
LORAX_TEMPLATE_SOURCE="${FECLORA_LORAX_TEMPLATES:-/usr/share/lorax/templates.d/99-generic}"
LORAX_TEMPLATE_DIR="${WORK_DIR}/lorax-templates"
[[ -d "${LORAX_TEMPLATE_SOURCE}/live/config_files/x86" ]] || {
  echo "Lorax live templates not found under ${LORAX_TEMPLATE_SOURCE}." >&2
  exit 1
}
cp -a "${LORAX_TEMPLATE_SOURCE}" "${LORAX_TEMPLATE_DIR}"
for grub_cfg in \
  "${LORAX_TEMPLATE_DIR}/live/config_files/x86/grub2-bios.cfg" \
  "${LORAX_TEMPLATE_DIR}/live/config_files/x86/grub2-efi.cfg"; do
  [[ -f "${grub_cfg}" ]] || { echo "Required Lorax GRUB template missing: ${grub_cfg}" >&2; exit 1; }
  sed -i -E \
    '/^[[:space:]]*linux(efi|16)?[[:space:]]/ { s/[[:space:]]+(rhgb|quiet|rd\.quiet|splash|[^[:space:]]*plymouth[^[:space:]]*)//g; s/[[:space:]]+$//; }; s/^set default=.*/set default="0"/; s/^set timeout=.*/set timeout=0/' \
    "${grub_cfg}"
  if ! grep -q '^set timeout_style=' "${grub_cfg}"; then
    sed -i '/^set timeout=0$/a set timeout_style=hidden' "${grub_cfg}"
  else
    sed -i 's/^set timeout_style=.*/set timeout_style=hidden/' "${grub_cfg}"
  fi
done
cp -a "${ROOT_DIR}/src/feclora" "${APP_STAGE}/src/feclora"

# The Anaconda build VM runs privileged %post scripts over the target root.
# Disable SELinux only in this disposable installer VM to avoid expected AVC
# audit noise; the generated Live ISO gets its own, separately verified args.
mkksiso --cmdline selinux=0 --add "${APP_STAGE}" "${KS_FILE}" "${INSTALL_ISO}" "${AUGMENTED_ISO}"

echo "[3/3] Creating Live ISO with ${BUILD_VCPUS} vCPUs and ${BUILD_RAM} MiB RAM..."
BOOT_ARGS=(console=tty0 rd.systemd.show_status=1 systemd.show_status=1 vt.global_cursor_default=0)
if [[ "$SELINUX_PERMISSIVE" == 1 ]]; then
  echo "WARNING: Building an ISO with SELinux permissive; review security before release."
  BOOT_ARGS+=(enforcing=0)
fi
LMC_ARGS=(
  --make-iso
  --iso "${AUGMENTED_ISO}"
  --ks "${KS_FILE}"
  --resultdir "${RESULT_DIR}"
  --project feclora
  --releasever "${RELEASEVER}"
  --ram "${BUILD_RAM}"
  --vcpus "${BUILD_VCPUS}"
  --iso-only
  --iso-name feclora-live.iso
  --lorax-templates "${LORAX_TEMPLATE_DIR}"
  --extra-boot-args "${BOOT_ARGS[*]}"
)
if [[ -n "${BUILD_PROXY}" ]]; then
  LMC_ARGS+=(--proxy "${BUILD_PROXY}")
fi
livemedia-creator "${LMC_ARGS[@]}"

ISO_FILE="${RESULT_DIR}/feclora-live.iso"
REPORT="${RESULT_DIR}/boot-initrd-text-check.txt"
[[ -s "$ISO_FILE" ]] || { echo "ISO build did not create $ISO_FILE." >&2; exit 1; }
SELINUX_MODE=enforcing
[[ "$SELINUX_PERMISSIVE" == 1 ]] && SELINUX_MODE=permissive
bash "${ROOT_DIR}/build/verify-iso-text-boot.sh" "$ISO_FILE" "$REPORT" "$SELINUX_MODE"

printf 'Build command completed in %ss. Inspect the ISO and logs under: %s\n' "${SECONDS}" "${RESULT_DIR}"
