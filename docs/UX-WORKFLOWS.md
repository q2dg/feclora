---
layout: default
title: Operator UX workflows
---

# Operator UX workflows

This document defines the GTK operator experience for the requested cloning, imaging, restore, unattended deployment and file-recovery tasks. It is a UX integration plan for the existing backend, not a claim that every workflow is already implemented or hardware-accepted.

## Design decision

Keep the existing GTK4/libadwaita application on tty1 and its privileged API boundary. Do not introduce another GUI toolkit or a second execution engine. Use one task-oriented wizard with conditional steps and shared device, repository, remote-node and review components.

The first screen is always **Interface language and keyboard layout**. Only after both choices are applied may the operator enter the home screen. Preserve the current ephemeral session preference and controlled Weston restart behavior.

Prefer progressive disclosure over a single very long form. A single-page form makes conditional fields, dangerous destinations and multi-node selections difficult to understand. All operator itineraries use the same GTK `ProgressiveWizard` controller (`feclora/workflow_wizard.py`) for stage visibility, Back/Continue state and step counters. Each task supplies only its relevant groups and retains its existing domain-specific validation and API actions. Hide irrelevant steps rather than presenting empty forms.

## Primary navigation

Home exposes four primary tasks:

1. **Clone** — local or remote, partition or disk, one or multiple destinations.
2. **Create image** — select a disk or one partition. Disk capture offers QCOW2 or Partclone + manifest, with per-partition RAW retry and complete-disk RAW fallback when no usable partition table/bundle plan exists; partition capture uses Partclone + manifest with automatic RAW retry when needed.
3. **Restore image** — local or remote repository, one or multiple targets, interactive or unattended.
4. **Recover files** — browse an image read-only and extract selected files/directories.

The home screen has no persistent sidebar or page selector. It presents exactly four large task cards. A contextual Home button appears in the header only after entering a workflow. Clone and Restore expose the corresponding Live-to-Live route from the same operation-selection step; remote job definition, Client admission and PXE controls remain contextual to that route. File recovery has its own task-specific stages but uses the same shared stepper. Secondary inventory, repository and deployment controls do not become permanent navigation.

## Shared wizard model

The wizard derives its steps from the selected operation. The common sequence is:

1. Task — selected on the home screen.
2. Scope and topology — local/remote, source/destination, one/many nodes.
3. Source — disk, partition, image, or remote node.
4. Destination — disk, partition, repository, virtual image, or remote node(s).
5. Options — format, compression, age protection, transport, unattended answer.
6. Review — capacity/geometry, identity, conflicts, destructive impact and confirmation.
7. Execution — progress, verification and per-target results.

Do not force all seven steps on every operation. For example, local partition clone needs only source, destination, review and execution; file recovery does not have a destructive target step.

### Device selector

Never identify a device only by /dev path. Each row should show device model/vendor, capacity, path, transport, WWN/serial where available, partition table, filesystem, mount/busy state and stable partition identity (PARTUUID). Distinguish source and target visually and display a source-to-target diagram.

Exclude the selected source from destination choices. Revalidate stable identity, capacity, sector size, mount state and topology immediately before execution. If identity cannot be established reliably, explain why the operation is unavailable rather than guessing.

### Repository selector

Show repository name, provider (local, SSH, NFS, SMB, S3), mount/identity state and last known inventory status. Do not label a remote repository healthy merely because a mountpoint exists: current repository inspection intentionally does not prove network reachability, free space or write health. Offer an explicit bounded connection/write test where supported, and report its result separately.

### Optional age encryption

Image encryption is an explicit opt-in selected by the operator for each capture. When it is disabled, capture proceeds without a passphrase or key setup and the resulting artifacts remain unencrypted. When enabled, apply age protection to the image payload artifacts using symmetric passphrase mode only; restore, verification, browsing and extraction request that passphrase only for encrypted artifacts. Recipient inventories and identity files are not supported. The option must not be hidden solely because the selected output is QCOW2 or Partclone + manifest; those backend paths must support the same contract before the option is exposed.

Compression is applied before age encryption when both are selected. Never store the passphrase in answer JSON, manifests, operation definitions, logs, command-line arguments or environment variables. Use the operation-scoped volatile handoff; clear the phrase after use on success, failure and cancellation.

## Operation flows

### Clone

| User task | Flow |
|---|---|
| Local partition → partition | Clone → This computer → Partition → select source partition → select destination partition → review exact byte range and destination overwrite → execute and verify |
| Local disk → disk | Clone → This computer → Disk → select source disk → select destination disk → review partition-table and full-disk overwrite → execute and verify |
| Local disk → multiple disks | Clone → This computer → Disk → select source → select multiple targets → show per-target compatibility and capacity → confirm each target set → execute with independent outcomes |
| Remote Live node → remote Live node, partition | Clone → Between Live computers → Partition → select source Server/Client and source partition → admit READY receiver(s) → each receiver selects and approves its own destination partition → review identities → execute authenticated stream and read-back verification |
| Remote Live node → remote Live node, disk | Same as above with disk geometry and GPT relocation rules; remote clone fan-out can target multiple READY Clients where enabled |

For local multi-disk cloning, show a target table with independent status (pending/running/verified/failed/cancelled). A failure on one target must not conceal the outcome of others. For remote clones, make it explicit that the receiver chooses and confirms its own destination; the source operator must not infer a remote /dev path.

### Create image

| User task | Flow |
|---|---|
| Partition image → local partition/repository | Create image → Partition → choose source partition → choose a different local filesystem repository/partition → image ID and compression → optional age-encryption choice → passphrase only if enabled → review source/repository separation and free-space test → create |
| Partition image → remote repository | Create image → Partition → choose source → SSH/NFS/SMB/S3 repository → select destination directory → compression → optional age-encryption choice → passphrase only if enabled → bounded repository test → create |
| Disk image → remote repository | Create image → Disk → select source disk → remote repository → QCOW2 or Partclone + manifest → compression where supported → optional age-encryption choice → passphrase only if enabled → review source geometry, output size and repository separation → create |
| Disk image in QCOW2 format | Create image → Disk → select source disk → choose QCOW2 as the image format → select local/remote repository → choose optional age encryption → review output path and available space → create and validate with qemu-img |

QCOW2 is one of two disk-image representations, alongside Partclone + manifest. It is not a separate operation. The operator selects a physical disk as the source and QCOW2 as the output format in the ordinary disk-image creation flow. Partition capture has only the Partclone + manifest representation; RAW is an internal fallback, never a selectable format. The resulting image is a normal Feclora artifact; age protection is applied only when the operator explicitly enables it.

### Restore image

| User task | Flow |
|---|---|
| Local image → local partition | Restore → Local repository → select partition image → select existing target partition → compatibility and destructive review → restore and verify |
| Remote image → one Live node | Restore → Remote repository → choose disk/partition image → target mode: this Live node or remote Client → choose USB/ISO Live or PXE for remote target → bind stable target identity → interactive or unattended → review → restore |
| Remote image → multiple Live nodes | Restore → Remote repository → choose image type → select/admit READY Clients → per-Client target bindings → choose unicast or supported multicast restore → choose USB/ISO Live or PXE → interactive or unattended → per-target review → coordinated restore and per-client verification |

For remote restore, ISO/USB Live and PXE are boot methods, not different restore engines. The same shared DeploymentJob should describe the operation. Show READY/ARM state, selected Client identity and each Client's target binding before the destructive dispatch. Never put age secrets into the HTTP answer file.

### Unattended restore

Every restore flow that supports unattended execution should offer an execution-mode choice near the end of configuration:

- **Interactive** — operator confirms the destination on the Live Client.
- **Unattended** — fetch a schema-validated answer/DeploymentJob from a configured HTTP URL. the Feclora PXE answer endpoint is HTTP-only; it does not offer HTTPS or TLS client authentication.

The URL field must be explicit and testable, for example `http://deploy.example/answers/lab-a.json`. HTTP without TLS is the deliberate PXE transport contract; do not silently upgrade, require TLS, or describe the absence of TLS authentication as a defect. Validate reachability, content type, schema version, job ID, explicit automatic-start/destructive-authorization policy, image/repository reference, target binding and expected device identity before dispatch. The current schema has no expiry field.

Answer files must not contain passphrases, SSH private keys, age identities, or other secrets. Use WWN/serial or disk identity plus PARTUUID as appropriate; reject ambiguous bindings. For a multi-node deployment, the shared answer defines each Client's target binding and policy, while the coordinator still gates dispatch on READY/ARM and explicit authorization. A Client without the operation-scoped age phrase must not begin destructive work.

The shared schema-v1 DeploymentJob supports multi-client disk/partition restore and ISO/USB or PXE boot. Contextual Server/PXE controls can start/stop the PXE service and publish/revoke the HTTP answer, but they are not yet integrated into the Restore assistant. Local restore profiles also remain outside the guided answer-URL flow.

### Recover files

Recover files → choose local/remote repository → choose disk image → verify the manifest digest → request an age passphrase only if the selected artifact is encrypted → inspect partition table → choose a partition → mount/expose read-only → browse folders → select files/directories → choose a different local destination → copy and verify extracted files.

The browser must never mount an image read-write. Prevent extraction into the image repository or the source device. Preserve permissions/timestamps where safe, report unsupported metadata, and show a clear result for partial extraction. File recovery is not the same operation as restoring a partition image.

## Review and destructive safety

The final review must name source and destination with model, capacity, stable identity and exact path. It must state whether a full disk, partition, or file range will be overwritten. For multi-target jobs, list every target and its independent compatibility result.

Require a typed confirmation bound to the exact target identity for destructive local operations. For remote operations, require explicit operator authorization plus a separate receiver-side target approval, or a previously validated unattended binding. Revalidate identity and geometry immediately before writes. Do not let a generic confirmation string survive a change of destination.

## Main screen inventory

1. Language + keyboard.
2. Home task cards.
3. Clone topology/scope.
4. Source device selector.
5. Local or remote destination selector.
6. Multi-target/Client admission list.
7. Image format/compression/age.
8. Unattended answer URL and validation.
9. Final destructive review.
10. Execution dashboard with per-device progress.
11. Image browser and selected-file extraction.

The implementation uses one shared stepper controller with task-specific stage definitions and the existing shared device/repository/remote-node helpers. Do not create a separate navigation engine or execution backend for each itinerary.

## TTY access

The Kickstart reserves tty1 for Weston/GTK and enables Fedora's `kmsconvt@tty2.service` as the sole maintenance console. Its kmscon configuration starts `/usr/bin/bash --login` directly on tty2; it does not install or invoke agetty. The root account password remains locked; this is an intentional local physical-console root shell for the disposable Live appliance, not a remote login mechanism. `kmsconvt`, `getty` and `autovt` are masked on tty3–tty63. Keep these boundaries explicit and test them in the boot image: tty1 must remain the GTK seat, tty2 must reach the root maintenance shell through kmscon, and tty3+ must not expose login shells.

## Implementation order

1. **Done:** configure tty2 through Fedora's kmsconvt service as the sole root maintenance console and add static boot configuration tests; validate actual tty login behavior in a booted ISO.
2. **Done — shared progressive stepper integrated:** the GTK Operations, Remote jobs and image-recovery flows now use the same `ProgressiveWizard` controller for stage navigation and visibility. Local Clone/Create image/Restore retain their existing operation IDs and API actions; Clone and Restore can launch the appropriate Live-to-Live route; file recovery progresses through repository/image, inspection/partition, browsing/file selection and extraction. The local, remote and recovery forms remain task-specific views, not duplicate execution engines.
3. **Done:** integrate the symmetric age passphrase handoff across disk/partition, LVM, Stratis and Btrfs capture/restore, verification and file browsing/extraction. Keep recipient-based encryption unsupported.
4. **Partially done:** contextual Server/PXE administration, including answer publication and revocation, is integrated from Remote jobs. Guided bounded connection/write checks for remote repositories remain to be completed and validated.
5. Add guided mounting of a selected local partition as an image repository. The current local repository manager only discovers and verifies partitions that are already mounted; repository selection in image workflows is already present.
6. Expose the existing local restore-profile API in the local Restore GTK workflow. The backend already supports listing, creating and executing disk/partition profiles; GTK currently does not call those actions. The guided flow must review the bound target, expiry and single-use state before explicit execution. Keep this separate from remote DeploymentJobs and their HTTP answer-file protocol.
7. Run the existing automated suite, then BIOS/UEFI, USB/ISO, PXE, two-node, multi-node and destructive-media acceptance on disposable hardware. Keep the streamed file-extraction implementation covered by automated tests; the remaining real-compositor interaction check is operator acceptance.

## Acceptance criteria

- Language and keyboard screen is always first on ISO and PXE boot.
- No task asks the operator for irrelevant parameters.
- Every destructive operation displays exact source/target identities and an explicit overwrite warning.
- Multi-target operations expose independent status and verification for every target.
- Every published image follows the project's age encryption contract; no passphrase is persisted or sent via HTTP.
- Unattended answers are schema-validated, bound to stable target identities and secret-free. The current schema has no expiry field; do not claim time-based expiry.
- File extraction is read-only at source and writes only to a distinct destination.
- tty1 is GTK, tty2 provides the explicitly configured root maintenance console, and no tty3+ login shell is available.
- Automated tests pass on the exact commit; real hardware/network acceptance is recorded separately.
