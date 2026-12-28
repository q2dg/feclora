# Feclora operator workflow

## Purpose

This document defines the operator-facing workflow for cloning, image creation,
restoration. It is an implementation contract
for the GTK4/libadwaita frontend and the existing privileged API. It does not
claim that a workflow is available merely because it appears in this specification.

## UX principles

1. Keep the mandatory first screen: interface language and keyboard layout.
2. Keep the existing GTK4/libadwaita application and API, but do not use a persistent left navigation sidebar in the Live environment.
3. Present exactly four primary task families: Clone, Create image, Restore image and Extract files from image. QCOW2 is an output format within the ordinary disk-image creation flow, not a separate task.
4. Use one progressive assistant with conditional fields, not one bespoke wizard
   per operation.
5. Separate source, destination, transport, boot method and execution mode.
6. Do not start destructive work from a selection screen. Require a review step
   and explicit destination confirmation.
7. Keep tty2 as the only root maintenance terminal. Do not expose root terminals
   on tty3 or higher.
8. Do not expose administrative pages in the Live graphical interface. Repository
   definitions and node services are provisioned outside the throwaway operator UI.

## Existing integration baseline

The four home-screen actions route into the existing local Operations form, Remote Jobs builder or Images browser. These remain task-specific views behind one navigation entry point; they are not yet one monolithic wizard. Server/PXE controls are contextual to remote deployment and are not a fifth home-screen action.
The local Operations form now advances progressively through task selection,
source/destination, operation-specific options and review/execution. The
Remote Jobs builder retains its existing operation/client/review stages.

The main task screen exposes Live-to-Live clone and opens the remote clone operation preselected. Remote clone and save use unicast. Restore defaults to Automatic transport: one Client receives a bounded TCP stream; multiple multicast-capable Clients use UDPcast only after every receiver passes a live multicast probe, otherwise the coordinator falls back to bounded TCP streams before START. Explicit Unicast and Multicast remain available. The application allocates the multicast group/port and each Client selects its receive interface from its routing table. A restore job can target multiple Clients in one coordinated job.

| Requested action | Existing backend and GTK entry point | Boundary to preserve |
|---|---|---|
| Local partition/disk clone; local disk to multiple disks | Implemented in Operations; batch targets run sequentially with independent results | No partition-to-multiple batch workflow is implied |
| Remote disk/partition clone between Live nodes | Implemented through Remote Jobs and the Server/Client clone stream; the main task screen now exposes a direct Live-to-Live entry with clone preselected | Both endpoints need the Live environment and local device approval; transport choice remains an internal execution detail |
| Partition/disk image to local or remote repository | Implemented for registered repositories | Remote repositories include WebDAV/WebDAVS, SSHFS, NFS and SMB/CIFS, plus S3. Local repositories support explicit mount/unmount of selected UUID-identified partitions |
| Disk capture: QCOW2 or Partclone + manifest; partition capture: Partclone + manifest | `Create image → Disk/Partition` uses the common capture flow. QCOW2 is available only for a complete disk; Partclone bundles use internal RAW fallback for unsupported partitions and exact disk ranges | QCOW2 has no separate compression; optional age encryption uses symmetric passphrases. Partclone failures retry the affected partition as RAW; if no usable partition table or complete bundle plan exists, capture falls back to a complete RAW disk image |
| Local disk/partition restore | Implemented in Operations | Destination must already exist and pass the relevant target checks |
| Remote disk/partition restore to one or multiple Live nodes | Implemented through one coordinated job using automatic, unicast or multicast transport | Per-client target selection/binding and readiness remain mandatory; multicast is UDPcast restore-only; transport is independent of ISO/PXE boot |
| Unattended remote disk/partition restore | Backend supports schema-v2 shared HTTP answer documents and coordinated disk/partition restore | One answer is shared by the client group; Non-PXE cohorts use explicit target bindings; unattended PXE uses an empty MAC list and selects one compatible internal disk per Client. GTK Server/PXE controls can publish an answer directly or fetch a `<image_id>.answer.json` sidecar beside a credential-free HTTP(S) `<image_id>.manifest.json`; the sidecar is bound to the exact manifest SHA-256. The PXE Server profile can be configured with that manifest URL, in which case the coordinator fetches and validates the sidecar and publishes the answer before starting DHCP. The publication controls also support reading the sibling sidecar directly from a selected managed filesystem or S3 repository; the coordinator uses repository credentials and reads only the manifest and sidecar. When no manifest URL is configured, PXE startup scans all configured managed filesystem and S3 repositories and publishes only one globally unique sidecar candidate. Zero or multiple candidates leave the PXE boot interactive; incomplete scans or invalid sidecars abort startup safely. Once published, DHCP option 224 advertises the
  coordinator's validated answer; a missing, unreachable or invalid
  DHCP-discovered answer leaves the Client in interactive Live mode. |
| Local answer-file selection | Implemented from Restore: select a detected partition, mount it read-only only if needed, choose the shared DeploymentJob JSON, validate it and join the coordinated job | This is not a local restore profile and does not persist across reboot; only mounts created by this flow are released by Feclora |
| Recover selected files from an image | Images page uses the read-only browser for current whole-disk QCOW2/Partclone images and partition Partclone/RAW images | LVM/LUKS mappings and multi-device Btrfs remain outside the browser |
| Optional image encryption | The operator explicitly enables age encryption per capture; when disabled, artifacts remain unencrypted and no phrase is requested | Disk QCOW2 and Partclone bundles, partition Partclone/RAW, LVM, Stratis and Btrfs streams support the opt-in envelope. Every encrypted consumer uses an explicitly supplied one-time symmetric passphrase through the operation-scoped handoff. Recipient identities are not supported. See IMAGE-ENCRYPTION.md |

This table describes existing implementation, not hardware acceptance. A GTK
control is enabled only where the corresponding API/backend contract exists;
missing combinations must remain unavailable until implemented and tested.

## Screen sequence and interaction model

The Live application is a fullscreen, undecorated kiosk window: no minimize,
maximize or close controls. Closing the window is not an operator action.

1. **Language and keyboard:** always the first screen. One Continue action applies both choices and restarts the graphical session.
2. **Main task chooser:** exactly four equally prominent actions: Clone, Create image, Restore image and Extract files from image.
3. **Operation-specific assistant:** ask the minimum required choices progressively; do not expose unrelated server, repository or system administration pages.
4. **Network preflight:** insert only when a remote node, remote repository or PXE endpoint is involved. Each Live node configures its own connection.
5. **Review:** summarize source, destination, topology, format, encryption, boot mode and destructive effect. Require exact confirmation before writes.
6. **Execution:** one progress/result screen, with independent per-target status for batch or multi-node operations.

The four task families should branch as follows:

- **Clone:** partition or disk → local or Live-to-Live → source → one or multiple local targets / one remote peer → network preflight when remote → review → copy.
- **Create image:** partition or disk → source → mounted local partition-backed repository (the operator can mount/unmount a selected supported partition) or remote WebDAV/WebDAVS/SSHFS/NFS/SMB/CIFS/S3 repository → Partclone (RAW fallback when required), or QCOW2 for whole disks → optional symmetric age passphrase → review → capture and verify. Remote image creation is written directly by the capturing Client; the coordinator does not relay or store the image payload.
- **Restore image:** local or remote source repository → partition or disk image → local target / one Live node / multiple Live nodes → Live or PXE boot for remote targets → interactive or unattended answer-file mode → network preflight when required → per-target review → restore.
- **Extract files:** local or supported remote repository → image → partition → read-only browser → selected files → local extraction destination. The browser does not expose arbitrary filesystem mounting or unsupported LVM/LUKS/multi-device Btrfs mappings.

For static IPv4, use address and CIDR prefix (equivalent to a subnet mask),
gateway and DNS. Keep DHCP as the default. Do not show the network stage for
purely local operations.

## Shared assistant

### Step 0 — Language and keyboard

This remains the first screen on every fresh Live boot. There is one **Continue**
action: it writes the selected language and keyboard layout to a temporary,
boot-local marker under `/run` (volatile memory, not persistent storage), writes
the Weston XKB configuration, and requests a controlled GTK/Weston restart. The
restarted application consumes that marker to open the main task screen instead
of showing the welcome screen twice during the same boot. A fresh Live boot has
no marker and always shows this screen again. No user session or language/keyboard
preference is saved across boots. There is no separate Apply keyboard button.

### Step 1 — Task family

Show four large task choices without a left sidebar:

- Clone: direct device-to-device copy; no image is created. Provide local clone choices and an explicit **Live-to-Live clone** entry that opens the existing Remote Jobs builder with `operation=clone` preselected.
- Create image: capture a disk as QCOW2 or Partclone + manifest, or a partition as Partclone + manifest. Unsupported partition filesystems use internal RAW fallback; RAW is not selectable.
- Restore: write an existing image to one or more targets.
- Recover files: browse an image and extract selected files.

Do not expose Server, Client administration, repository management, network administration, history, inventory or system settings in the Live operator interface. Remote clone and restore network configuration must remain inside their respective operation workflows.

### Step 2 — Operation scope

Ask only the dimensions relevant to the selected family:

- Object: partition or whole disk.
- Topology: local, node-to-node, one target or multiple targets.
- Execution: interactive or unattended (restore only).
- Boot: every remote destination must explicitly select an already-running Live environment or PXE. This is a required choice, not an optional checkbox.

PXE is a boot method, not a data transport. Remote save and clone use unicast. Restore defaults to automatic transport negotiation: one Client uses bounded TCP; multiple Clients use UDPcast only after all receivers pass a live multicast probe, otherwise they fall back to bounded TCP streams before START. Explicit unicast and multicast remain selectable. The group/port are generated by the application; the Client chooses its receive interface automatically.

### Shared network preflight — conditional stage

Show this stage whenever an operation crosses Live nodes or uses a remote service/repository. It is shared by Live-to-Live clone, remote image capture, remote restore (including multi-node restore), PXE restore and any future coordinated deployment flow; it is not a separate administration page.

- Configure the local Live node's selected NetworkManager connection profile. Offer DHCP (automatic) or static IPv4 (address and prefix); gateway and DNS are optional and must be requested only when needed. Never assume that configuring the coordinator configures a peer.
- In a two-Live operation, each endpoint applies its own network settings locally before discovery/connection. The source and destination assistants must show which node is being configured. A coordinator may inspect peer reachability but must not silently change a peer's interface through the job protocol.
- In a mass restore, configure and verify the coordinator/server first, then require each receiver to obtain a usable address and report READY before it becomes an eligible target. For PXE, verify the client boot/network path to the configured HTTP boot and answer endpoints; PXE boot assets and answers use HTTP; deployment control uses plain TCP without TLS.
- Verify the selected interface, assigned IPv4 address, route to the peer/server and application-level reachability before any destructive review can be approved. For multicast restore, also validate that the selected network path supports the required multicast traffic; do not infer multicast reachability from a successful unicast check.
- Apply NetworkManager changes with its timed rollback checkpoint. If activation or verification fails, roll back and keep the operation blocked. Do not persist these settings beyond the disposable Live session unless a workflow explicitly requires otherwise.
- Display a per-node network status (configured, address acquired, reachable, failed) and the exact interface/address used. Do not expose unrelated host/network administration controls.

The current discovery/UI path exposes eligible non-loopback interfaces even without an IPv4 address and lists compatible NetworkManager profiles even when inactive or not yet bound to a device. The contextual setup block is always available in Remote Jobs and is loaded lazily in Operations and Images when a remote or S3 repository is selected. Each Live configures only its own interface; the coordinator never changes a peer remotely. DHCP/static apply uses the guarded NetworkManager rollback checkpoint. Multicast restore additionally validates multicast capability and verifies receiver datagram delivery before arming destructive work.

### Step 3 — Source and destination

Clone:
- Select source disk/partition.
- Select one destination or a list of destination devices / remote Live clients.
- Treat source as read-only.
- Validate source/target identity, geometry and capacity independently.

Create image:
- Select source disk/partition.
- Select local partition or configured remote repository.
- Select supported format and compression.
- Offer age encryption as an explicit optional choice. Request a passphrase only when the operator enables it; otherwise capture proceeds without encryption.

Restore:
- Select image and repository.
- Select target node(s) and target disk/partition.
- Select Live or PXE boot for remote nodes.
- For multi-node jobs, show per-client eligibility and status.

Recover files:
- Select local or remote repository and image.
- Inspect and verify the image before browsing.
- Select a partition, browse directories and select files.
- Extract to a safe destination; never write recovered files back into the
  source image.

### Step 4 — Options

Only show relevant options:

- Image format and compression.
- Optional age encryption, explicitly selected by the operator. When disabled, publish unencrypted artifacts and do not request a passphrase.
- Integrity verification.
- Repository details and the already-verified network interface. Network addressing belongs to the shared network preflight, not to an unrelated advanced-options field.
- Unattended answer source for restore operations: HTTP URL or an explicitly selected local partition/USB file.
- Advanced options behind an expander.

Compression must happen before encryption when both are selected. The encryption choice must remain optional; do not request a phrase or block capture when it is disabled. QCOW2 payloads use the same optional symmetric age envelope as Partclone/RAW artifacts. QCOW2 has no separate compression stage; encryption remains opt-in and must never trigger a passphrase prompt when disabled.

### Step 5 — Review and authorize

Show a read-only summary including:

- Source and target device identities (path plus stable identifiers where
  available).
- Device type, size and compatibility checks.
- Repository, image ID, format and protection settings.
- Remote node count and each node's eligibility.
- Boot mode and execution mode.
- Exact destructive target confirmation.

A failed preflight must block execution. A multi-target operation must report
each target independently; one failure must not hide other results.

### Step 6 — Execution and result

Use one progress view with:
- Overall state and per-node state.
- Bytes processed, throughput and progress when the backend reports them.
- Verification result and operation identifier.
- Error details and safe cancellation where supported.

Do not fabricate percentages or ETA when the backend does not report enough data.

## Requested workflow matrix

| Workflow | Family | Scope / topology |
|---|---|---|
| Local partition to partition clone | Clone | Partition, local |
| Local disk to disk clone | Clone | Disk, local |
| Local disk to multiple disks clone | Clone | Disk, local multi-target |
| Remote partition to partition clone | Clone | Partition, two Live nodes |
| Remote disk to disk clone | Clone | Disk, two Live nodes |
| Partition image to local partition | Create image | Partition, local repository |
| Partition image to remote repository | Create image | Partition, WebDAV/WebDAVS/SSHFS/NFS/SMB/CIFS/S3 |
| Disk image to remote repository | Create image | Disk, WebDAV/WebDAVS/SSHFS/NFS/SMB/CIFS/S3 |
| Whole-disk QCOW2 image | Disk image | Whole disk, QCOW2 output |
| Local partition image to local partition | Restore | Partition, local |
| Remote partition image to one node | Restore | Partition, Live or PXE |
| Remote disk image to one node | Restore | Disk, Live or PXE |
| Remote partition image to multiple nodes | Restore | Partition, Live or PXE, unicast streams or shared multicast |
| Remote disk image to multiple nodes | Restore | Disk, Live or PXE, unicast streams or shared multicast |
| Unattended versions of the restore workflows | Restore | Shared answer via HTTP or explicitly selected local partition/USB file |
| Extract files from local/remote image | Recover files | Image browser and extraction |

## Unattended restore security contract

- For PXE unattended restore, the PXE admission endpoint selects the interactive or unattended boot path from the active deployment. When an unattended answer is published, admitted clients are chained automatically to its job-specific boot script; no per-client boot-file assignment or manual iPXE chain configuration is required. With no active unattended deployment, PXE boots the ordinary interactive Feclora Live environment. The PXE HTTP service deliberately does not offer HTTPS.
- Validate the shared schema version, job UUID, operation, repository ID,
  authorized Client MAC and stable target binding before starting.
- Bind the answer file to the intended image, target identity and operation.
- The Feclora PXE answer endpoint is deliberately plain HTTP and does not authenticate the publisher. Do not describe the answer download as authenticated.
  Treat the configured network as trusted; retain job-scoped publication,
  local duplicate-job rejection, explicit automatic-start policy and per-client
  stable target binding. Do not claim that the current schema has an expiry field.
- Do not embed private age identities or reusable secrets in the answer file.
- Keep an auditable record of the answer-file identifier, digest and decision.
- If the current backend cannot enforce a property, the UI must not claim it does.

Unattended restoration uses the shared schema-v2 DeploymentJob answer. It can be downloaded from the coordinator over HTTP or explicitly selected from a local partition/USB device; the latter does not create or store a local profile. Both paths validate the same schema, coordinator endpoint, dynamic admission policy and local target-selection policy before joining the coordinated job.

## Gaps against the requested workflow set

The following are real integration gaps, not reasons to add a parallel engine:

- Local repositories use explicit operator-controlled mount/unmount of selected UUID-identified partitions. Image operations acquire a usage lease and release it at operation completion; they do not automatically unmount a repository that the operator may intend to reuse.
- Remote unattended restore uses the shared schema-v2 DeploymentJob. The local partition/USB answer-file selection is integrated in Restore; HTTP answer publication and the PXE boot-entry URL remain contextual to Remote Jobs/Server/PXE controls rather than one guided end-to-end Restore flow.
- The shared PXE answer is HTTP-only. The subsequent Client/Server control channel also uses plain TCP without TLS; neither channel authenticates peers.
- HTTP(S) image origins are supported for restore and extraction; WebDAV/WebDAVS, SSHFS, NFS and SMB/CIFS filesystem repositories and S3 object repositories are supported. For distributed restore, only the coordinator reads/verifies the origin and serves clients over bounded TCP or UDPcast. PXE HTTP publishes boot assets and answer files, not image payloads.
- Age passphrases are collected separately and passed through an operation-scoped volatile handoff; never put them in the HTTP answer JSON.

Keep each remaining gap unavailable in the UI until its matching backend/API contract is connected and covered by tests. Image payload delivery is UDPcast for multicast restore (and the existing bounded TCP stream for unicast); do not introduce a coordinator HTTP image relay. PXE boot assets and answer-file delivery remain separate HTTP services.

## Target UX for the remaining requested workflows

This section records the requested next behavior; it is **not a claim that the
missing backends are already implemented**. Keep the four home-screen actions
and reuse the existing storage, image, deployment and GTK API services where
their contracts fit. Do not expose a choice until its backend path and tests
exist.

### Clone

1. Choose **Partition** or **Whole disk**.
2. Choose **On this computer** or **Between two Live computers**.
3. Select the source. For local cloning, select one destination partition/disk;
   for disk-to-many, select the destination disks as a list.
4. For Live-to-Live, identify the source and peer node and configure each
   machine's own network only if required.
5. Review the exact source and every destination, including stable device
   identity and overwrite warning, then confirm once per destructive target.

Do not offer partition-to-many until a real use case and backend exist; the
requested batch operation is disk-to-many. Do not turn a direct clone into an
image workflow.

### Create image

1. Choose **Partition** or **Whole disk**, then select the source.
2. Choose the destination repository:
   - **Local USB/disk:** select a supported partition, inspect filesystem and
     free space, explicitly mount it, then choose/create the image directory.
     The mount remains available until the operator unmounts it; an active
     operation lease prevents unmount while it is in use.
   - **Remote:** choose WebDAV/WebDAVS, SSHFS, NFS, SMB/CIFS or S3. HTTP(S) is
     an image-origin protocol for restore/extraction, not a writable capture
     repository.
3. Choose a format appropriate to the object:
   - Partition: Partclone; transparently retry as RAW when Partclone cannot
     represent the filesystem.
   - Disk: Partclone bundle plus manifest; use RAW when the layout cannot be
     represented safely, or offer QCOW2 as the alternative whole-disk format.
   - Never offer QCOW2 for a partition. Do not expose RAW fallback as a normal
     selectable format when it is an automatic safety fallback.
4. Offer optional symmetric age passphrase encryption. Ask for the passphrase
   only when encryption is enabled; never persist it or put it in an answer
   file/job definition.
5. Review source, repository, free space, format, compression and encryption;
   capture, verify and publish the manifest last.

The local partition mount is explicitly managed by the operator and remains
mounted for reuse until unmounted. Operation leases are released on every exit
path and prevent concurrent unmount. The Live session itself remains
disposable: only the image written to the selected repository survives reboot.

### Restore image

1. Choose the image source: a local disk/USB partition (mount read-only for
   browsing) or a configured remote origin. The coordinator may access
   SSHFS, NFS, SMB/CIFS, S3, HTTP/HTTPS or WebDAV/WebDAVS; provider support is
   conditional on the corresponding backend.
2. Choose **Restore on this computer** or **Send to Live/PXE computers**.
3. For local restore, select the image and target partition/disk, then review
   and confirm the exact target.
4. For remote restore, the coordinator alone opens and verifies the image
   origin, then serves clients through UDPcast multicast or bounded TCP
   unicast streams. Clients need only reach the coordinator; they do not
   receive remote repository credentials and do not mount the origin. This is
   not an HTTP image-payload relay. PXE boot assets and answer-file delivery
   remain separate HTTP services.
5. Select Live or PXE as the client boot method. For ISO/Live clients, choose
   interactive restore or select an answer file from the same repository as
   the image. For PXE, the boot service checks for the job-bound answer file:
   if present and valid, chain the unattended path; if absent, boot the normal
   Feclora Live environment and show the interactive restore flow. An invalid
   or mismatched answer must fail closed, not silently fall back to a different
   image or target.

The HTTP image-payload endpoint is a data-plane choice; it does not by itself
replace the job-control/READY/ARM protocol. Unless the product requirement is
explicitly changed, keep those responsibilities separate. Plain HTTP provides
no confidentiality, peer authentication or origin authentication; a digest
received over the same untrusted HTTP path is not proof of origin. The
coordinator must verify the repository image before serving it, clients must
verify every artifact against the job-bound manifest, and the network must be
isolated and trusted. Never put an age passphrase in the answer file. If the
existing one-time passphrase handoff over plain TCP is retained, disclose that
it is also unencrypted and unauthenticated. If the requirement is that clients
use HTTP for *all* coordinator traffic, encrypted unattended restore must stay
unavailable until a separate passphrase-delivery contract is defined.
6. Select one or multiple clients, configure coordinator/client networking
   where required, review the image, all target identities and the execution
   mode, then arm the job. Report each client independently.

The answer file must bind the image identifier/digest, image type, target
selection policy and job identity. It must be discoverable from the same
repository as the image, but secrets (including age passphrases) must never be
stored in it. PXE answer discovery is implemented separately from image-payload delivery.
At PXE startup, the coordinator scans configured managed filesystem and S3
repositories and publishes an answer only when exactly one valid sidecar is
found globally; the sidecar is checked against the exact manifest digest and
repository binding before DHCP starts. A configured credential-free HTTP(S)
manifest URL and explicit selection of a managed repository are alternative
publication sources. No candidate or multiple candidates leave ordinary
interactive PXE boot; an incomplete scan or invalid candidate aborts startup.
Generic ISO/USB Live boots do not discover answers through DHCP and still
require explicit answer-file selection in Restore. PXE starts the Live
environment; the coordinator distributes the image using bounded TCP or
UDPcast, not an HTTP image-payload relay.

Job-bound PXE answer discovery is implemented. At PXE startup, the
coordinator scans configured managed filesystem and S3 repositories and
publishes an answer only when exactly one valid sidecar is found globally;
the sidecar is checked against the exact manifest digest and repository
binding before DHCP starts. A configured credential-free HTTP(S) manifest
URL and explicit selection of a managed repository are alternative
publication sources. No candidate or multiple candidates leave ordinary
interactive PXE boot; an incomplete scan or invalid candidate aborts startup.
Generic ISO/USB Live boots do not discover answers through DHCP and still
require explicit answer-file selection in Restore. For distributed restore,
the coordinator reads and verifies the remote image origin and serves Clients
over bounded TCP or UDPcast; it is not an HTTP payload relay, and Clients do
not receive remote-origin credentials. For remote image creation, the
capturing Client writes directly to its configured repository. Local
repository mounts are explicitly managed by the operator and protected by
operation leases.

### Extract files from image

1. Choose a local USB/disk partition or supported remote repository; mount a
   local source read-only for the operation.
2. Select the image and the partition to inspect.
3. Browse read-only, select files/directories and choose a different local
   destination partition or mounted filesystem.
4. Confirm the extraction destination and extract. Never write recovered
   files into the source image or its repository.

### Network and Live-session rules

Network setup is a conditional step, not a permanent menu: show DHCP by
default, with static IPv4 address, subnet mask/prefix, gateway and DNS as
optional fields. Configure only the local node currently being operated;
never imply that the coordinator silently configures its peers. Keep all
settings, mounts, temporary answer data and credentials in volatile
session/runtime storage. Nothing in the Live system is expected to survive a
reboot; durable images and exported files must be written to an explicitly
selected external destination.

## Existing Feclora integration points

- `feclora/gui_gtk.py`: GTK4 frontend and page routing.
- `feclora/ui_catalog.py`: page labels and translated operator copy.
- `feclora/operation_catalog.py`: semantic local operation identifiers.
- `feclora/operation_plan.py`: local operation planning and validation.
- `feclora/gtk_api.py` / `feclora/ui_api.py`: frontend API boundary.
- Existing backend services and API contracts may continue to support
  repositories, remote jobs and deployment coordination;
  they must be exposed only through operation-specific controls in the Live
  operator interface. Administrative page implementations are not entry points
  in the throwaway Live workflow.

Do not duplicate backend operations in the GTK layer. The wizard should build
validated API requests using existing contracts, and any new capability must
first have an explicit backend/API schema.

## Implementation sequence

1. Completed: the home screen exposes four task cards and keeps QCOW2 within the ordinary Create image flow. There is no standalone administrative entry in the main navigation; Server/PXE controls remain contextual to remote deployment and should be folded into the Restore assistant's boot/answer-file step.
2. Keep local disk/partition cloning and sequential disk-to-many cloning on
   the existing engines; make topology and target count explicit in the flow.
3. Route remote disk/partition cloning through the existing Server/Client
   contracts, with local source/target approval and clear unicast limits.
4. Completed: Create image uses the canonical manifest-backed QCOW2 path; optional symmetric age encryption is supported by QCOW2 capture, restore and verification through the common artifact pipeline.
5. Keep all image representations on the same operation-scoped age passphrase path; do not introduce recipient identities or a QCOW2-specific encryption mechanism.
6. Keep Restore's local, remote, multi-node, Live/PXE and interactive/unattended choices explicit. The shared HTTP answer contract supports unattended disk and partition restore; the same answer can be selected from a local partition/USB. PXE answer publication remains contextual to Server/PXE controls, while PXE admission automatically chooses the published unattended path for admitted clients when an unattended deployment is active. Generic ISO/USB boots still require explicit answer-file selection.
7. Expose read-only image browsing and selected-file extraction as the fourth task; keep it separate from block-level image restoration.
8. Completed for the current operator paths: `network_devices` exposes non-loopback links without requiring an IPv4 address; compatible inactive/unbound profiles are selectable. The local network setup component is shown in Remote Jobs and conditionally in Operations/Images for remote or S3 repositories. Each Live configures itself; the coordinator cannot reconfigure a peer.
9. Completed in software: automated tests cover interface/profile discovery, DHCP/static validation, rollback handling, remote readiness, multicast interface checks and receive-probe gating. Real ISO, firmware, hardware and multi-host network acceptance remains owner-run.

## Acceptance criteria

- Language and keyboard are always the first screen.
- Every requested workflow is either enabled with a tested backend contract or
  clearly marked unavailable; no decorative/nonfunctional action is shown.
- No destructive request can bypass review and exact target authorization.
- Every multi-target destination is independently validated and reported.
- age controls are hidden or disabled when the selected format/backend does
  not support them.
- tty2 remains the sole root terminal; tty3 and higher are not root login paths.
- No administrative page is reachable from the Live operator navigation.
- Network configuration is available only as a contextual step in workflows
  that require it; DHCP/static changes are verified and automatically rolled
  back on failure.
