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
root maintenance terminal remains on tty2. The keyboard selector currently applies the
selected Linux keymap with `loadkeys`, so its effect is limited to virtual
consoles (including the maintenance TTY). It does not change GTK input under
Wayland: Weston owns the graphical XKB keymap and is currently launched with
`--no-config`. The welcome screen explicitly reports this limitation rather
than implying that the graphical keyboard has changed. A future implementation
must configure Weston before compositor startup and handle a controlled
compositor restart; `loadkeys` is not a Wayland keyboard configuration tool.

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
