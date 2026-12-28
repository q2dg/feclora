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
- **Local repository lifecycle:** selected UUID-identified partitions are
  mounted explicitly by the operator under `/run`, then leased while an image
  operation uses them. Explicit mount/unmount is intentional: the operator
  chooses when a local/USB repository is available, and Feclora must not
  unmount a repository that the operator mounted for reuse. Continue testing
  usage-lock contention, identity changes and reboot-loss behavior; automatic
  operation-scoped mounting is not a requirement.
- **Remote repository interoperability:** WebDAV/WebDAVS, SSHFS, NFS, SMB/CIFS
  and S3 definitions and operation paths are implemented. Expand automated
  failure-path coverage for provider outages, stale mounts, interrupted
  publication, credential failures, cleanup and service restart. Add
  integration acceptance against real WebDAV, SSHFS, NFS, SMB/CIFS and S3
  services where practical.
- **Restore data plane:** automatic transport negotiation is implemented:
  one Client uses bounded TCP; multiple multicast-capable Clients use UDPcast
  only after every receiver passes a live multicast probe; otherwise the
  coordinator falls back to bounded TCP streams before START. Continue
  exercising real multi-host receiver loss and UDPcast interoperability.
  Preserve the architecture: the coordinator alone accesses remote image
  origins for distributed restore, verifies/stages their content, and serves
  Clients through UDPcast or bounded TCP. Do not add an HTTP payload relay or
  make Clients access restore-origin credentials. For remote image creation,
  the capturing Client writes directly to its configured repository; the
  coordinator must not relay or store the image payload. PXE HTTP remains for
  boot assets and answer files.
- **PXE answer discovery and image binding:** implement the
  `<image_id>.answer.json` sidecar lookup at the same origin as
  `<image_id>.manifest.json`. The sidecar envelope is schema version 1 and
  contains `manifest_sha256` plus the shared DeploymentJob under `job`;
  `feclora.network.pxe_sidecar` validates the envelope, exact manifest
  bytes, image ID and unattended restore job. The coordinator can now fetch
  the manifest and sibling sidecar from one credential-free HTTP(S) origin,
  reject redirects and oversized documents, and feed the validated job into
  the existing PXE publication path. The PXE Server profile can also be configured with a specific manifest URL;
  on service start, the coordinator fetches and validates its sidecar and
  publishes the answer before enabling DHCP, so a client cannot race the
  publication. This configured-origin automation currently supports HTTP(S)
  manifests only; selected-repository sidecar lookup is now available for managed WebDAV(S), SSHFS,
  NFS, SMB/CIFS and S3 repositories. The coordinator uses its own managed
  credentials and reads only the manifest and sidecar, then verifies the exact
  manifest digest before publication. PXE-profile startup also scans all
  configured managed filesystem and S3 repositories without requiring an image
  ID. It publishes only when exactly one sidecar candidate exists globally and
  validates its manifest digest and repository binding before DHCP starts.
  Zero or multiple candidates leave PXE interactive; an incomplete repository
  scan or invalid candidate aborts startup rather than risking a partial or
  arbitrary selection.
  Existing DHCP option 224 discovery then lets PXE Live clients retrieve the
  validated shared answer. Missing, unreachable or invalid DHCP-discovered
  answers now leave the Live session interactive; explicit job-scoped
  handoffs still fail closed.
- **PXE and multi-Client deployment:** extend unattended answer failure-path
  tests and Server-side result reconciliation where required by the product
  contract. The interactive PXE handoff carries the job UUID, coordinator
  endpoint and admitted client MAC into Live. GTK inspects the job, presents
  local target and network-interface choices, requires operation-specific
  typed target approval, and starts the persistent Client service with the
  advertised control port. The Client revalidates the target before READY;
  the Server must separately ARM before writes begin. Automated CI and
  isolated-network BIOS/UEFI acceptance of this complete path remain pending.
  Admission remains bounded by configured client count and/or timeout; no
  per-MAC DHCP assignment or client-specific chain configuration is required.
  Plain HTTP and TCP without TLS are deliberate transport decisions, not
  outstanding work.
- **Cross-component failure tests:** keep exact-commit CI green for the
  regression suite; perform live service-restart and real two-host
  receiver-loss acceptance separately.
- **Localization and distribution:** replace remaining hardcoded operator
  strings with catalog entries, obtain native-speaker review of the
  machine-generated catalogs and complete visual review of enabled locales,
  including RTL behavior. Maintain the backup, upgrade, rollback and
  release-evidence runbook.

## Release acceptance is separate

A successful source test, static check or CI run does not establish BIOS/UEFI
boot, physical-media safety, live-provider interoperability or real-network
deployment. Those checks are listed in
[MAINTAINER-ACCEPTANCE.md](MAINTAINER-ACCEPTANCE.md) and
[BUILD.md](BUILD.md). Do not describe a release as accepted until the owner
records the required evidence.
