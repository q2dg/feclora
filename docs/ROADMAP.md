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

## Active audit work

The current review is tracked as six parallel workstreams:

1. Complete the ten remaining PO catalogs and review terminology, placeholders,
   plural forms and consistency before enabling any locale in GTK.
2. Deep-audit storage, network, deployment and recovery modules, including
   destructive-operation preflight, atomic publication, remote repository
   leases, multicast coordination and crash cleanup.
3. Verify contracts across GTK, the privileged API and persistent services:
   action allowlists, request/response schemas, progress events, systemd unit
   behavior, cancellation and service lifecycle.
4. Compare implemented behavior with the feature matrix, guides and acceptance
   procedures; identify incomplete workflows and documentation that overstates
   or misdescribes implementation.
5. Review security boundaries, error propagation, concurrent access, durable
   state transitions and recovery behavior under process, host and network
   failures. Destructive operations must fail closed and must not be replayed
   automatically after interruption.
6. Review CI, CodeQL, dependency management, shell/Python validators and test
   coverage; verify the result against the exact commit rather than assuming
   that a test file or workflow configuration proves success.

Client-authenticated TLS and UDPcast payload encryption are explicitly outside
the requested scope and are not outstanding work items.

- **Disk recovery:** GNU ddrescue acquisition, mapfile persistence,
  identity-bound resume and finalization are implemented and covered by
  automated fault-injection tests. Remaining work is owner-run acceptance on
  disposable failing media, including an actual reboot/resume cycle on the
  shipped Live system; the engine itself is not an unimplemented feature.
- **Btrfs:** consider a richer GTK selector for incremental dependency chains.
  Coordinated multi-device block-image capture and profile-aware layer restore
  remain outside the implemented scope.
- **LUKS:** design an opened-mapping workflow only after plaintext byte scope,
  key handling and restore semantics are explicitly approved. Opened-mapping
  restore, LUKS2-on-LV restore, provisioning and rekeying are not implemented.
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
- **Quality and distribution:** complete operational-form and message
  localization; review scanner findings and maintain the backup, upgrade,
  rollback and release-evidence runbook.

## Release acceptance is separate

A successful source test, static check or CI run does not establish BIOS/UEFI
boot, physical-media safety, live-provider interoperability or real-network
deployment. Those checks are listed in
[MAINTAINER-ACCEPTANCE.md](MAINTAINER-ACCEPTANCE.md) and
[BUILD.md](BUILD.md). Do not describe a release as accepted until the owner
records the required evidence.
