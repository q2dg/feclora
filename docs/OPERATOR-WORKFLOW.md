# Feclora operator workflow

## Purpose

This document defines the operator-facing workflow for cloning, image creation,
restoration, P2V conversion and file recovery. It is an implementation contract
for the GTK4/libadwaita frontend and the existing privileged API. It does not
claim that a workflow is available merely because it appears in this specification.

## UX principles

1. Keep the mandatory first screen: interface language and keyboard layout.
2. Keep the existing GTK4/libadwaita application and API, but do not use a persistent left navigation sidebar in the Live environment.
3. Present four primary task families: Clone, Create image, Restore and Recover files. P2V is a whole-disk QCOW2 representation within Create image, not a separate family.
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

The requested workflows do not all enter through one screen yet. The current GTK integration is split across the local Operations form, the
three-stage Remote Jobs builder and the Images browser. Administrative panels
are not part of the operator interface.
The local Operations form now advances progressively through task selection,
source/destination, operation-specific options and review/execution. The
Remote Jobs builder retains its existing operation/client/review stages.

The main task screen exposes Live-to-Live clone and opens the remote clone operation preselected. Remote clone and save use unicast. Restore offers a Unicast/Multicast selector: unicast opens one independent TLS payload stream per READY Client; multicast sends each image artifact once with UDPcast to all selected receivers. The application allocates the multicast group/port and each Client selects its receive interface from its routing table. A restore job can target multiple Clients in one coordinated job.

| Requested action | Existing backend and GTK entry point | Boundary to preserve |
|---|---|---|
| Local partition/disk clone; local disk to multiple disks | Implemented in Operations; batch targets run sequentially with independent results | No partition-to-multiple batch workflow is implied |
| Remote disk/partition clone between Live nodes | Implemented through Remote Jobs and the Server/Client clone stream; the main task screen now exposes a direct Live-to-Live entry with clone preselected | Both endpoints need the Live environment and local device approval; transport choice remains an internal execution detail |
| Partition/disk image to local or remote repository | Implemented in Operations and repository selection | Filesystem repositories include local, SSHFS, NFS and SMB/CIFS; S3 support is provider/operation-specific |
| Physical disk to QCOW2 (P2V) | Canonical `Capture disk` with QCOW2 creates a manifest-backed image; a separate legacy `capture_p2v` action still writes `.p2v.json` sidecars | The legacy path is duplicated and pending retirement; neither QCOW2 path currently supports age encryption or outer compression |
| Local disk/partition restore | Implemented in Operations | Destination must already exist and pass the relevant target checks |
| Remote disk/partition restore to one or multiple Live nodes | Implemented through one coordinated job using unicast or multicast | Per-client target selection/binding and readiness remain mandatory; multicast is UDPcast restore-only; transport is independent of ISO/PXE boot |
| Unattended remote disk/partition restore | Implemented for schema-v1 shared HTTP(S) answer documents | One answer is shared by the client group; MAC selects each node's stable WWN/serial or parent identity plus PARTUUID binding |
| Unattended local restore | Local restore profiles support unattended whole-disk and partition restore from matching RAW manifests | This is a root-owned local profile with stable disk identity (WWN/serial) and PARTUUID binding for partitions, not an HTTP answer URL; proportional-layout restore is not supported by this executor |
| Recover selected files from an image | Images page uses the read-only browser for RAW/QCOW2 whole-disk images and standalone RAW/Partclone partition-image manifests | LVM/LUKS mappings and multi-device Btrfs remain outside the browser |
| Optional age encryption on image creation | Implemented for compatible RAW and Partclone artifacts, including supported disk bundles and partition images | QCOW2 currently cannot be age-encrypted; this is a capability gap against the requested all-format age option. Private identities never belong in an answer file |

This table describes existing implementation, not hardware acceptance. A GTK
control is enabled only where the corresponding API/backend contract exists;
missing combinations must remain unavailable until implemented and tested.

## Shared assistant

### Step 0 — Language and keyboard

This remains the first screen on every fresh Live boot. There is one **Continue**
action: it saves the selected language and keyboard layout in `/run`, writes the
Weston XKB configuration, and requests a controlled GTK/Weston restart. The
restarted application then opens the main task screen. There is no separate
Apply keyboard button. These choices do not survive a fresh boot.

### Step 1 — Task family

Show four large task choices without a left sidebar:

- Clone: direct device-to-device copy; no image is created. Provide local clone choices and an explicit **Live-to-Live clone** entry that opens the existing Remote Jobs builder with `operation=clone` preselected.
- Create image: capture a disk or partition into a repository. P2V is selected here by choosing a whole disk and QCOW2.
- Restore: write an existing image to one or more targets.
- Recover files: browse an image and extract selected files.

Do not expose Server, Client administration, repository management, network administration, history, inventory or system settings in the Live operator interface. Remote clone configuration must remain part of the clone workflow.

### Step 2 — Operation scope

Ask only the dimensions relevant to the selected family:

- Object: partition or whole disk.
- Topology: local, node-to-node, one target or multiple targets.
- Execution: interactive or unattended (restore only).
- Boot: every remote destination must explicitly select an already-running Live environment or PXE. This is a required choice, not an optional checkbox.

PXE is a boot method, not a data transport. Remote save and clone use unicast. Restore may use either unicast (one independent TLS payload stream per Client) or multicast (one UDPcast stream shared by all READY receivers). The group/port are generated by the application; the Client chooses its receive interface automatically.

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
- Offer only age passphrase encryption, and only for formats/backend paths that implement it.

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
- age symmetric encryption using a one-time passphrase only.
- Integrity verification.
- Repository details and network interface.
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
| Partition image to remote repository | Create image | Partition, SSH/NFS/etc. |
| Disk image to remote repository | Create image | Disk, SSH/NFS/etc. |
| Physical disk to QCOW2 | P2V | Disk, virtual image |
| Local partition image to local partition | Restore | Partition, local |
| Remote partition image to one node | Restore | Partition, Live or PXE |
| Remote disk image to one node | Restore | Disk, Live or PXE |
| Remote partition image to multiple nodes | Restore | Partition, Live or PXE, unicast streams or shared multicast |
| Remote disk image to multiple nodes | Restore | Disk, Live or PXE, unicast streams or shared multicast |
| Unattended versions of the restore workflows | Restore | Answer file via HTTP(S) |
| Extract files from local/remote image | Recover files | Image browser and extraction |

## Unattended restore security contract

- Accept an HTTP(S) answer-file URL, not arbitrary shell commands.
- Validate the response schema, version, expiry and operation binding before
  presenting the job as eligible.
- Bind the answer file to the intended image, target identity and operation.
- The Feclora PXE answer endpoint is deliberately plain HTTP, without TLS or client authentication. Do not describe the answer download as authenticated. Treat the configured network as trusted; retain schema validation, job scoping, expiry/replay checks, explicit automatic-start policy and per-client stable target binding. The later deployment control/data path has its own documented behavior.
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

1. Consolidate the existing selector into the four task families above; place
   QCOW2/P2V under Create image and keep advanced/admin operations out of the
   primary task list.
2. Keep local disk/partition cloning and sequential disk-to-many cloning on
   the existing engines; make topology and target count explicit in the flow.
3. Route remote disk/partition cloning through the existing Server/Client
   contracts, with local source/target approval and clear unicast limits.
4. Keep Create image source scope, repository, format, compression and age
   options together. Retire the duplicate P2V sidecar capture only after its
   remaining import/export consumers are accounted for.
5. Close the QCOW2 age-encryption gap if the selected artifact pipeline can
   support it without creating a second encryption mechanism.
6. Keep Restore's local, remote, multi-node, Live/PXE and interactive/unattended
   choices explicit; remote schema-v1 answers support disk and existing-partition
   targets, while local unattended profiles currently cover whole disks only.
7. Keep file recovery in the Images workflow; whole-disk and standalone
   partition-image browsing are already implemented. Add no duplicate browser.
8. Add automated coverage for changed UI/API contracts; real ISO, firmware,
   hardware and multi-host network acceptance remains owner-run.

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
