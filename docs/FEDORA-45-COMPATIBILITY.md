# Fedora 45 compatibility baseline

Feclora targets Fedora Linux 45 x86_64 for the Live runtime and ISO build
host. The base system is installed from Fedora's official repositories using
the Kickstart package manifest and DNF dependency resolution.

## Official graphical runtime

The production operator interface is GTK4/libadwaita on Weston, running on
tty1. The image installs the distribution packages directly:

- `weston` (which brings its required Weston libraries and compositor runtime)
- `gtk4`
- `libadwaita`
- `python3-gobject`
- `python3-cairo`

Cairo and its supporting libraries are resolved through Fedora package
dependencies. Feclora does not build, patch, re-version, or stage custom RPMs
for Cairo, Weston, GTK4 or libadwaita. There is no Mock/dist-git source
rebuild prerequisite and no custom RPM audit gate.

The application source is copied into
`/usr/share/feclora/python/feclora` by the Kickstart post-install stage.
Python GTK bindings are provided by Fedora's system packages, not pip.

## Native Wayland session

The GTK service starts Weston on DRM/KMS with kiosk-shell on tty1. The
application selects GDK's Wayland backend, clears inherited X11 display
variables and refuses to start without `WAYLAND_DISPLAY`. The service uses
a dedicated PAM/logind session and libseat's logind backend. The independent
root maintenance terminal remains on tty2.

Kickstart explicitly excludes Xorg, XWayland and Openbox server packages.
This policy concerns the graphical servers and runtime path; it does not
attempt to rebuild Fedora's official libraries or reject every transitive
library that may mention X11. Fedora's normal dependency closure is accepted.

## Validation and release gates

1. Confirm the selected Fedora 45 repositories resolve the official
   `weston`, `gtk4`, `libadwaita`, `python3-gobject` and
   `python3-cairo` packages.
2. Run `make -f build/Makefile validate` for static configuration checks and
   hardware-independent tests.
3. Build the Live ISO on a Fedora 45 x86_64 host with KVM and the official
   Fedora DVD installer ISO.
4. Inspect the installed package set and the build logs.
5. Boot BIOS and UEFI guests and verify the GTK first-render marker, tty1
   ownership, tty2 maintenance access and recovery behavior.
6. Complete physical hardware acceptance separately.

A passing source test does not prove that Fedora's package transaction
resolves, that the ISO builds, or that Weston acquires DRM/logind correctly.
Do not claim ISO or boot acceptance without running those operations on the
target environment.
