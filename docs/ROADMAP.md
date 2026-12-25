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
- **Image/P2V convergence:** canonical RAW, QCOW2 and Partclone/RAW disk images are available, but the separate GTK/API `capture_p2v` path still publishes a QCOW2 plus `.p2v.json` sidecar. Retire that duplicate path in favor of canonical `Capture disk → QCOW2`; keep sidecar import/export only if a concrete external consumer requires it. Materializing an existing whole-disk image as a virtual disk and optional guest adaptation are not implemented. QCOW2 currently cannot use age encryption or outer compression, which remains a gap against the requested age option for image creation.
- **Btrfs:** consider a richer GTK selector for incremental dependency chains.
- **Repository resilience:** expand automated failure-path coverage for
  SSHFS/NFS/SMB and S3, including stale mounts, provider outages, interrupted
  publication, cleanup and service restart.
- **PXE and multi-Client deployment:** extend unattended answer failure-path
  tests and Server-side result reconciliation where required by the product
  contract. Interactive Live PXE, unattended answer-file restore and multicast
  remain separate workflows.
  Client-authenticated TLS and UDPcast payload encryption are explicitly out of
  scope by owner decision; do not treat their absence as an outstanding task.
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
