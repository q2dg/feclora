---
layout: default
title: Build and validate the live ISO
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

# Build and validate the Live ISO

This runbook covers the Fedora 45 x86_64 Live appliance. GTK4/libadwaita on
Weston is the sole operator interface on tty1. tty2 remains the independent
root maintenance terminal. The graphics stack is installed from Fedora's
official repositories; no custom GTK, Weston, Cairo or libadwaita RPMs are
built or staged by Feclora.

Static checks and unit tests do not establish that an ISO builds or boots.
Keep BIOS, UEFI and physical-hardware acceptance results separate from
automated test results.

## Build host

Use Fedora 45 x86_64 with working Fedora repositories, KVM access, QEMU,
Lorax, xorriso and enough free space for the installer ISO and build tree.
Install dependencies with:

```bash
make -f build/Makefile deps
```

Obtain the official Fedora 45 x86_64 DVD ISO and verify its SHA-256 against
Fedora's published checksum. Then set the input path:

```bash
export FEDORA_INSTALL_ISO="$PWD/Fedora-45-x86_64-DVD.iso"
test -f "$FEDORA_INSTALL_ISO"
```

The project intentionally does not switch Fedora baselines automatically.
Update and test the baseline before substituting a different release.

## Validate and build

Run the complete hardware-independent validation suite and build preflight:

```bash
make -f build/Makefile validate
make -f build/Makefile preflight FEDORA_INSTALL_ISO="$FEDORA_INSTALL_ISO"
make -f build/Makefile build FEDORA_INSTALL_ISO="$FEDORA_INSTALL_ISO"
```

`make -f build/Makefile validate` reports translation coverage for all 25 target locales, checks every PO file with GNU `msgfmt` (including format placeholders), verifies that all 25 catalogs are complete and placeholder-safe, and compiles the catalogs in check-only mode. All 25 locales are exposed in the GTK language selector; linguistic review can continue without hiding a locale.

`make -f build/Makefile validate` checks native Wayland configuration, Fedora package selection,
tty1/tty2 ownership, Python source compilation and hardware-independent unit
tests. GitHub Actions runs this suite exclusively on Python 3.15, matching the Fedora 45 system-Python baseline. Python 3.12 and 3.14 are not CI targets. It does not build an ISO or
certify the runtime on physical hardware.

The ISO build stages the Python application, adds it to a temporary installer
ISO, and runs `livemedia-creator` with QEMU virtualization. The resulting
`out/iso/feclora-live.iso` is checked for BIOS and UEFI console arguments and
absence of Plymouth from the shipped boot initramfs. The Live image starts the
unprivileged GTK/Weston interface on tty1 after visible kernel/systemd messages.
The independent root maintenance terminal remains on tty2. KMSCON is masked
on tty1 (owned by Weston) and tty3–tty63; tty2 is deliberately assigned to
the root maintenance console. The getty, autovt and KMSCON instances on
tty3–tty63 are masked so no secondary login prompt is exposed.

Kickstart installs Fedora's official `weston`, `gtk4`, `libadwaita`,
`python3-gobject` and `python3-cairo` packages directly. DNF resolves their
normal Fedora dependencies. Feclora does not rebuild or replace these RPMs.
The application itself is staged as Python source into the Live filesystem. Before staging, the build compiles all 25 gettext catalogs into `feclora/locale`; the GTK runtime loads those MO files by stable message key.

SELinux permissive mode remains the diagnostic default and adds
`enforcing=0` to the ISO boot arguments. Use
`FECLORA_SELINUX_PERMISSIVE=0` to build an enforcing image; permissive mode
audits denials but does not enforce them. Review AVC denials before selecting
enforcing mode for release.

The temporary Anaconda installer VM is booted with `selinux=0` to avoid AVC
noise from its privileged `%post` scripts. This does not alter SELinux in the
generated Live image; the ISO verifier rejects `selinux=0` in its boot
entries.

## BIOS and UEFI smoke test

With QEMU and OVMF installed, run:

```bash
python3 tests/vm/run-boot-smoke.py --iso out/iso/feclora-live.iso
```

This headless test verifies that both firmware variants boot and GTK
reports its first rendered window over a test-only virtio-serial channel. It
does **not** capture the terminal display or prove that a human can use every
workflow. Manually boot both firmware modes with a visible QEMU display and
verify boot messages, the tty1 handoff, keyboard navigation, VT switching to
tty2 and service recovery.

## Manual boot acceptance

- [ ] BIOS and UEFI select the first GRUB entry without a visible menu.
- [ ] System boot messages remain visible until GTK takes over tty1; no
      persistent black screen or boot splash appears.
- [ ] `feclora-gtk.service` runs GTK on tty1 as the locked, unprivileged
      `feclora` account.
- [ ] The first-boot language and keyboard-layout selectors work.
- [ ] Tab, Shift+Tab, arrows, Enter and Space reach and activate the operator
      controls, including long and scrollable forms.
- [ ] The root terminal action opens the independent raw tty2 maintenance VT;
      exiting the shell returns to the interface on tty1. The tty2 root shell
      has no password prompt, so physical access must be restricted.
- [ ] Fedora 45 KMSCON is masked on tty1 and tty3–tty63; tty2 is the sole
      enabled KMSCON maintenance console. No getty/autovt login is exposed on
      tty3–tty63.
- [ ] The UI reaches the fixed allowlisted helper through sudo; no general
      passwordless shell or unrestricted root command is available to
      `feclora`.
- [ ] Server/PXE preflight, local storage confirmation and error states are
      visible without relying on mouse input.
- [ ] A reboot recovers unfinished local operations as interrupted and starts
      GTK on tty1.
- [ ] Kernel command line, firmware details, ISO checksum and test results are
      recorded.

Only use disposable virtual disks for destructive-workflow acceptance.
Never attach a host system disk to a test VM.

The GTK service is the configured production interface. Owner-run BIOS/UEFI and physical acceptance remain separate release gates.
