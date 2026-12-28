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
- **Image pipeline:** disk capture uses QCOW2 or Partclone + manifest; partition
  capture uses Partclone + manifest with automatic internal RAW fallback for
  unsupported filesystems. QCOW2 uses the optional age envelope; separate
  compression is intentionally unavailable for QCOW2.
- **Btrfs:** consider a richer GTK selector for incremental dependency chains.
- **Repository providers and local media:** add HTTP/HTTPS and
  WebDAV/WebDAVS as image-origin providers. The local manager/API and GTK
  Create image/Images views now support explicit mount/unmount of selected
  UUID-identified partitions under `/run`; complete operation-scoped automatic
  cleanup and tests for a real mount/unmount lifecycle, active usage locks,
  failure cleanup and reboot behavior. Preserve bounded-memory I/O and keep
  private disk staging only where complete-artifact verification must precede
  destructive writes. S3 currently stages downloads on coordinator disk,
  not RAM.
- **UDPcast deployment integration:** retain the existing separation between
  the plain-TCP control plane and the UDPcast multicast data plane. Complete
  and test the end-to-end restore path for all supported image origins:
  the coordinator reads and verifies the selected repository artifact, sends
  it once through UDPcast to READY receivers, and each Client stages and
  verifies it before any destination write. Do not add an HTTP image relay;
  PXE's HTTP service remains limited to boot assets and answer files.
- **PXE answer discovery:** implement job-bound answer-file discovery at the
  configured image origin. A valid matching answer selects unattended PXE
  restore; absence or invalidity must fall back to ordinary interactive Live
  boot without starting a destructive operation.
- **Repository resilience:** expand automated failure-path coverage for
  SSHFS/NFS/SMB and S3, including stale mounts, provider outages, interrupted
  publication, cleanup and service restart.
- **PXE and multi-Client deployment:** extend unattended answer failure-path
  tests and Server-side result reconciliation where required by the product
  contract. The interactive PXE handoff carries the job UUID, coordinator
  endpoint and admitted client MAC into Live. GTK inspects the job, presents
  local target and network-interface choices, requires the operation-specific
  typed target approval, and starts the persistent Client service with the
  advertised control port. The Client service revalidates the target before
  reporting READY; the Server must still perform its separate ARM action
  before writes begin. Automated CI and isolated-network BIOS/UEFI acceptance
  of this complete path remain pending. Admission remains bounded by the
  configured client count and/or timeout; no per-MAC DHCP assignment or
  client-specific chain configuration is required. Plain HTTP and TCP without
  TLS are deliberate transport decisions, not outstanding work.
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
