# GTK4 / Wayland production architecture

## Current status

GTK4/PyGObject/libadwaita on Weston is the production interface on tty1.
The Live image installs these components from Fedora's official repositories.
The independent root maintenance terminal remains on tty2.

There are no Feclora-built graphical RPMs. Cairo, Weston, GTK4 and
libadwaita are not patched or rebuilt; Fedora's package manager resolves
their supported runtime dependencies. The Python application is staged as
source into the Live filesystem and uses Fedora's system PyGObject bindings.

The GTK source contains all 14 navigation sections. Validation covers
privileged API actions, parameter shapes, defaults, form validation,
destructive confirmations, progress, cancellation, retry behavior, error
recovery and persisted state. Remaining acceptance evidence is tracked
separately from source-level tests.

## Required graphics architecture

- Fedora's `weston` package, using DRM/KMS and kiosk-shell.
- Fedora's `gtk4` and `libadwaita` packages.
- Fedora's `python3-gobject` and `python3-cairo` packages.
- GDK uses `GDK_BACKEND=wayland`; the frontend removes `DISPLAY` and
  fails before importing GTK when `WAYLAND_DISPLAY` is missing.
- Weston starts with `--no-config -B drm --renderer=pixman --shell=kiosk-shell.so`
  and does not receive `--xwayland`.
- GTK uses `GSK_RENDERER=cairo`.
- Kickstart excludes Xorg, XWayland and Openbox server packages.

The project accepts Fedora's official package builds and dependency closure.
It does not impose a custom no-X11-library RPM policy, rebuild Fedora
graphics packages, or require Mock, dist-git or locally generated RPMs.

## Semantic parity audit

For each operator workflow, validate the GTK implementation and tests at the
form and state-transition level:

1. Input fields, types, required/optional status, defaults and parameter names.
2. Validation order and messages, including server-side preflight calls.
3. Destructive confirmation scope, destination identity and irreversible
   effects; cancellation must not bypass confirmation.
4. Asynchronous request state, progress units, operation IDs and stale-page
   callback handling.
5. Cancellation request/acknowledgement races, repeated clicks and the
   possibility of partially written destinations.
6. Terminal states: completed, failed, cancelled, interrupted and unknown;
   status polling errors must not imply that a job stopped.
7. Refresh, retry, recovery and persistence after navigation or process loss.
8. Secret handling: no passphrases or credentials in logs, API events,
   persisted UI state or exception text.

The audit must cover all 14 sections, not only the 18 named disk operations.
Every semantic difference must be documented and either corrected or approved
as an intentional product change. Add behavioral tests for each workflow;
AST/string checks and action-name comparisons are insufficient.

## Weston session and appliance integration

Before enabling GTK:

- Run Weston as the unprivileged feclora user, not root.
- Establish a real PAM/logind session and verify XDG_RUNTIME_DIR,
  WAYLAND_DISPLAY, libseat logind seat acquisition and DRM device access.
- Ensure no inherited DISPLAY or XAUTHORITY; do not provide X11 sockets.
- Confirm Weston owns tty1 and DRM, kiosk-shell keeps the application
  fullscreen, and a compositor/application crash has a deterministic
  recovery path.
- Verify the root maintenance service on tty2 remains independently usable
  while Weston owns tty1; exiting maintenance returns to tty1.
- Keep KMSCON and getty from competing for the appliance VTs.

## Release gates

- [ ] Fedora's official Weston, GTK4, libadwaita, PyGObject and Cairo packages
      resolve in the target Fedora 45 transaction.
- [ ] Semantic parity audit completed for all 14 sections and workflows.
- [ ] Behavioral GTK tests cover forms, parameters, confirmation, progress,
      cancellation, errors, retries and recovery.
- [ ] Weston/logind/libseat/DRM/VT session accepted.
- [ ] Automated project tests and ISO build pass on the exact commit.
- [ ] BIOS and UEFI VM boot and visible interaction accepted.
- [ ] Physical hardware, keyboard, display recovery and tty2 maintenance
      accepted and recorded.

Do not claim a successful ISO build, VM boot, BIOS/UEFI acceptance or
physical hardware acceptance unless that exact operation has been run and
recorded.
