# Fedora 45 compatibility baseline

Feclora targets Fedora Linux 45 x86_64 for both the Live runtime and ISO build
host. The base system is installed from Fedora's official repositories using
the Kickstart package manifest and DNF dependency resolution.

## Official graphical runtime

The production operator interface is GTK4/libadwaita on Weston, running on
tty1. Feclora installs the distribution packages directly:

- `weston`
- `gtk4`
- `libadwaita`
- `python3-gobject`
- `python3-cairo`

DNF resolves their normal dependency closure. Feclora does not build, patch,
re-version or stage custom RPMs for GTK4, libadwaita, Weston or Cairo. There is
no Mock/dist-git source-rebuild prerequisite or custom-RPM audit gate.

The application is installed as Python source under
`/usr/share/feclora/python/feclora`. GTK bindings come from Fedora system
packages, not pip.

## Native Wayland session

The GTK service starts Weston on DRM/KMS with kiosk-shell on tty1. The
application selects GDK's Wayland backend, clears inherited X11 display
variables and refuses to start without `WAYLAND_DISPLAY`. The service uses a
dedicated PAM/logind session and libseat's logind backend; the independent
root maintenance terminal remains on tty2.

Weston reads its XKB settings from `/run/feclora/weston.ini`. A systemd-tmpfiles
rule seeds that file from the packaged US default at boot. On the welcome
screen, Continue validates the selected layout and interface language, writes
the XKB configuration and session selections under `/run`, applies the Linux
virtual-console keymap with `loadkeys`, and requests a controlled restart of
`feclora-gtk.service`. The restarted GTK process restores the language and
keyboard selection from the root-owned, read-only session file. These files
are runtime state and disappear on reboot; no keyboard or language preference
is written to persistent HOME or `/etc`.

The separate Apply keyboard action still uses `loadkeys` only and therefore
changes virtual consoles, not GTK input. Wayland input is configured through
Weston's XKB settings, not through `loadkeys`.

Kickstart excludes Xorg, XWayland and Openbox server packages. This policy
applies to the graphical server/runtime path; Fedora's normal transitive
library dependencies are accepted.

## Validation

Build-host prerequisites, package installation, static checks, ISO creation,
BIOS/UEFI smoke tests and manual boot acceptance are maintained in the
[build and validation runbook](BUILD.md). This page defines the compatibility
baseline, not a second copy of that procedure.

A passing source test does not prove that Fedora's package transaction
resolves, that the ISO builds, or that Weston acquires DRM/logind correctly.
Do not claim ISO or boot acceptance without running the corresponding checks
on the target environment.
