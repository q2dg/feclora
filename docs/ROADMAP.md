# Engineering roadmap

This page records **remaining engineering work only**. It is not a second
feature inventory or a release-acceptance checklist:

- [Feature and compatibility matrix](FEATURE-MATRIX.md): implemented scope,
  limitations and verification status.
- [Build and validation](BUILD.md): host prerequisites, software checks,
  ISO build and BIOS/UEFI boot procedure.
- [Maintainer acceptance](MAINTAINER-ACCEPTANCE.md): real hardware, destructive
  media, external services and multi-host release evidence.
- [Operator guides](GUIDES.md): user-facing workflows.
- [Engineering references](GUIDES.md#engineering-references): implementation
  contracts, formats and safety boundaries.

## Remaining engineering work


- **Disk recovery:** GNU ddrescue acquisition, mapfile persistence,
  identity-bound resume and finalization are implemented and covered by
  automated fault-injection tests. Remaining work is owner-run acceptance on
  disposable failing media, including an actual reboot/resume cycle on the
  shipped Live system; the engine itself is not an unimplemented feature.
- **Image pipeline:** disk capture uses QCOW2 or Partclone + manifest; partition capture uses Partclone + manifest with automatic internal RAW fallback for unsupported filesystems. QCOW2 uses the optional age envelope; separate compression is intentionally unavailable for QCOW2.
- **Btrfs:** consider a richer GTK selector for incremental dependency chains.
- **Repository providers and image delivery:** add HTTP/HTTPS and WebDAV/WebDAVS as image-origin providers, and add the requested coordinator HTTP payload endpoint for remote restore. The coordinator must read the selected origin (including a locally mounted USB repository) and serve the image to Live/PXE clients over plain HTTP; clients must not need origin credentials or mount the origin. Keep this coordinator payload relay distinct from the PXE boot/answer service and from the current TCP/UDPcast deployment transports; do not silently mix the protocols or claim the new path exists before it is implemented and tested. The requested PXE flow also needs job-bound answer-file discovery at the image origin: a valid answer selects unattended boot, while absence selects the ordinary interactive Live boot. Preserve bounded-memory I/O: stream mounted repository files in bounded chunks and keep private disk staging only where complete-artifact verification must precede destructive writes. S3 currently stages downloads on coordinator disk, not RAM. Complete the operation-scoped local-partition chooser/mount flow for USB-backed image storage; the current local manager only discovers already-mounted filesystems.
- **Repository resilience:** expand automated failure-path coverage for
  SSHFS/NFS/SMB and S3, including stale mounts, provider outages, interrupted
  publication, cleanup and service restart.
- **PXE and multi-Client deployment:** extend unattended answer failure-path
  tests and Server-side result reconciliation where required by the product
  contract. The interactive PXE handoff now carries the job UUID, coordinator
  endpoint and admitted client MAC into Live. GTK inspects the job, presents
  local target and network-interface choices, requires the operation-specific
  typed target approval, and starts the persistent Client service with the
  advertised control port. The Client service revalidates the target before
  reporting READY; the Server must still perform its separate ARM action before
  writes begin. Automated CI and isolated-network BIOS/UEFI acceptance of this
  complete path remain pending. Admission remains bounded by the configured
  client count and/or timeout; no per-MAC DHCP assignment or client-specific
  chain configuration is required. Plain HTTP and TCP without TLS are
  deliberate transport decisions, not outstanding work.
- **Cross-component failure tests:** keep exact-commit CI green for the
  regression suite; perform live service-restart and real two-host
  receiver-loss acceptance separately.
- **Localization and distribution:** obtain native-speaker review of the ten
  machine-generated catalogs and complete visual review of enabled locales,
  including RTL behavior; maintain the backup, upgrade, rollback and
  release-evidence runbook.

## Release acceptance is separate

A successful source test, static check or CI run does not establish BIOS/UEFI
boot, physical-media safety, live-provider interoperability or real-network
deployment. Those checks are listed in
[MAINTAINER-ACCEPTANCE.md](MAINTAINER-ACCEPTANCE.md) and
[BUILD.md](BUILD.md). Do not describe a release as accepted until the owner
records the required evidence.
