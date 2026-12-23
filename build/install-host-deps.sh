#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
# Keep the build-host dependency set here: this script is its sole installer.
packages=(
  lorax
  lorax-lmc-virt
  qemu-kvm
  edk2-ovmf
  xorriso
  dracut
  gettext
)

for package in "${packages[@]}"; do
  [[ "${package}" =~ ^[A-Za-z0-9][A-Za-z0-9+_.-]*$ ]] || {
    echo "Invalid package name in installer package list: ${package}" >&2
    exit 1
  }
done

if [[ "${EUID}" -eq 0 ]]; then
  dnf install -y "${packages[@]}"
elif command -v sudo >/dev/null 2>&1; then
  sudo dnf install -y "${packages[@]}"
else
  echo "Run as root or install sudo to install build dependencies." >&2
  exit 1
fi
