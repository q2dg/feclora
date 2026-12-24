# Feclora operator workflow

## Purpose

This document defines the operator-facing workflow for cloning, image creation,
restoration, P2V conversion and file recovery. It is an implementation contract
for the GTK4/libadwaita frontend and the existing privileged API. It does not
claim that a workflow is available merely because it appears in this specification.

## UX principles

1. Keep the mandatory first screen: interface language and keyboard layout.
2. Keep the existing GTK4/libadwaita application, navigation sidebar and API.
3. Present five task families: Clone, Create image, Restore, P2V and Recover files.
4. Use one progressive assistant with conditional fields, not one bespoke wizard
   per operation.
5. Separate source, destination, transport, boot method and execution mode.
6. Do not start destructive work from a selection screen. Require a review step
   and explicit destination confirmation.
7. Keep tty2 as the only root maintenance terminal. Do not expose root terminals
   on tty3 or higher.
8. Keep administrative pages (Server, Clients, repositories, network, history,
   inventory and system) outside the operation wizard.

## Existing integration baseline

The requested workflows do not all enter through one screen yet. The current
GTK integration is split deliberately across the local Operations form, the
three-stage Remote Jobs builder, the Images browser and the Server/PXE panels.
The local Operations form now advances progressively through task selection,
source/destination, operation-specific options and review/execution. The
Remote Jobs builder retains its existing operation/client/review stages.

| Requested action | Existing backend and GTK entry point | Boundary to preserve |
|---|---|---|
| Local partition/disk clone; local disk to multiple disks | Implemented in Operations; batch targets run sequentially with independent results | No partition-to-multiple batch workflow is implied |
| Remote disk/partition clone between Live nodes | Implemented through Remote Jobs and the Server/Client clone stream | Unicast one-to-one; both endpoints need the Live environment and local device approval |
| Partition/disk image to local or remote repository | Implemented in Operations and repository selection | Filesystem repositories include local, SSHFS, NFS and SMB/CIFS; S3 support is provider/operation-specific |
| Physical disk to QCOW2 (P2V) | Implemented in Operations | QCOW2 is self-contained and does not use the RAW path's separate age encryption or compression |
| Local disk/partition restore | Implemented in Operations | Destination must already exist and pass the relevant target checks |
| Remote disk/partition restore to one or multiple Live nodes | Implemented through Remote Jobs / DeploymentJob; ISO and PXE Live clients use the shared restore dispatcher | Per-client target selection/binding and readiness remain mandatory; unicast/multicast is separate from ISO/PXE boot |
| Unattended remote disk/partition restore | Implemented for schema-v1 shared HTTP(S) answer documents | One answer is shared by the client group; MAC selects each node's stable WWN/serial or parent identity plus PARTUUID binding |
| Unattended local restore | Local restore profiles support unattended whole-disk restore | This is a root-owned local profile, not an HTTP answer URL; local unattended partition restore is not exposed by that profile path |
| Recover selected files from an image | Images page uses the read-only browser for RAW/QCOW2 whole-disk images and selected partitions | It does not browse a standalone partition-image artifact as a filesystem image |
| Optional age encryption on image creation | Implemented for compatible RAW disk and partition image artifacts | Do not show age for QCOW2 P2V; private identities never belong in an answer file |

This table describes existing implementation, not hardware acceptance. A GTK
control is enabled only where the corresponding API/backend contract exists;
missing combinations must remain unavailable until implemented and tested.

## Shared assistant

### Step 0 — Language and keyboard

This remains the first screen on every fresh Live boot. The separate Apply
keyboard action changes Linux virtual consoles only. Continue saves the selected
language and layout in `/run`, writes the Weston XKB configuration, and requests
a controlled GTK/Weston restart; the restarted application then opens the main
navigation. These choices do not survive a fresh boot.

### Step 1 — Task family

Show five large task choices:

- Clone: direct device-to-device copy; no image is created.
- Create image: capture a disk or partition into a repository.
- Restore: write an existing image to one or more targets.
- P2V: capture a physical disk into a QCOW2 virtual disk.
- Recover files: browse an image and extract selected files.

### Step 2 — Operation scope

Ask only the dimensions relevant to the selected family:

- Object: partition or whole disk.
- Topology: local, node-to-node, one target or multiple targets.
- Execution: interactive or unattended (restore only).
- Boot: already running Live environment or PXE (remote restore only).

PXE is a boot method, not a data transport. Multicast/unicast is a transport
choice and must be presented separately.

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
- Offer age encryption only for compatible image formats and backend paths.

Restore:
- Select image and repository.
- Select target node(s) and target disk/partition.
- Select Live or PXE boot for remote nodes.
- For multi-node jobs, show per-client eligibility and status.

P2V:
- Select physical source disk.
- Select QCOW2 destination/repository and image identifier.
- Explain that guest boot/driver compatibility must be validated in a VM.

Recover files:
- Select local or remote repository and image.
- Inspect and verify the image before browsing.
- Select a partition, browse directories and select files.
- Extract to a safe destination; never write recovered files back into the
  source image.

### Step 4 — Options

Only show relevant options:

- Image format and compression.
- age recipient encryption / supported one-time passphrase mode.
- Integrity verification.
- Remote transport and repository details.
- Unattended answer-file URL for restore operations.
- Advanced options behind an expander.

Compression must happen before encryption. Never imply that QCOW2 is age-encrypted
by the current disk-capture path: the existing guidance describes QCOW2 as
self-contained and not age-encrypted. The UI must derive availability from the
backend capability rather than showing an unusable toggle.

### Step 5 — Review and authorize

Show a read-only summary including:

- Source and target device identities (path plus stable identifiers where
  available).
- Device type, size and compatibility checks.
- Repository, image ID, format and protection settings.
- Remote node count and each node's eligibility.
- Boot mode, transport and execution mode.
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
| Partition image to remote repository | Create image | Partition, SSH/NFS/etc. |
| Disk image to remote repository | Create image | Disk, SSH/NFS/etc. |
| Physical disk to QCOW2 | P2V | Disk, virtual image |
| Local partition image to local partition | Restore | Partition, local |
| Remote partition image to one node | Restore | Partition, Live or PXE |
| Remote disk image to one node | Restore | Disk, Live or PXE |
| Remote partition image to multiple nodes | Restore | Partition, Live or PXE |
| Remote disk image to multiple nodes | Restore | Disk, Live or PXE |
| Unattended versions of the restore workflows | Restore | Answer file via HTTP(S) |
| Extract files from local/remote image | Recover files | Image browser and extraction |

## Unattended restore security contract

- Accept an HTTP(S) answer-file URL, not arbitrary shell commands.
- Validate the response schema, version, expiry and operation binding before
  presenting the job as eligible.
- Bind the answer file to the intended image, target identity and operation.
- Require authenticated publication/authorization and protect against replay.
- Do not embed private age identities or reusable secrets in the answer file.
- Keep an auditable record of the answer-file identifier, digest and decision.
- If the current backend cannot enforce a property, the UI must not claim it does.

The current PXE answer publication workflow and restore-profile mechanism should
be reused where their contracts match. Missing unattended capabilities must be
implemented in the backend before enabling the corresponding UI choices.

## Existing Feclora integration points

- `feclora/gui_gtk.py`: GTK4 frontend and page routing.
- `feclora/ui_catalog.py`: page labels and translated operator copy.
- `feclora/operation_catalog.py`: semantic local operation identifiers.
- `feclora/operation_plan.py`: local operation planning and validation.
- `feclora/gtk_api.py` / `feclora/ui_api.py`: frontend API boundary.
- Existing Images, Repositories, Remote jobs, Deployments, Client jobs,
  Restore profiles and Server pages remain the sources of administrative
  functionality.

Do not duplicate backend operations in the GTK layer. The wizard should build
validated API requests using existing contracts, and any new capability must
first have an explicit backend/API schema.

## Implementation sequence

1. Introduce the shared task-family and workflow metadata, with unit tests.
2. Add the family landing page and route existing local operations through it
   without removing the current operation controls.
3. Add source/destination and topology steps for local cloning.
4. Integrate remote node-to-node cloning using existing Server/Client contracts.
5. Unify image capture options, repository selection and age capability checks.
6. Unify restore preflight, Live/PXE boot selection and multi-node review.
7. Extend answer-file validation and backend support for every unattended mode.
8. Extend image browsing/extraction to partition images where backend support
   is missing.
9. Add end-to-end acceptance tests for destructive safety, PXE, multicast,
   remote repositories, age encryption and partial multi-target failures.

## Acceptance criteria

- Language and keyboard are always the first screen.
- Every requested workflow is either enabled with a tested backend contract or
  clearly marked unavailable; no decorative/nonfunctional action is shown.
- No destructive request can bypass review and exact target authorization.
- Every multi-target destination is independently validated and reported.
- age controls are hidden or disabled when the selected format/backend does
  not support them.
- tty2 remains the sole root terminal; tty3 and higher are not root login paths.
- Existing administrative pages and API contracts remain available.
