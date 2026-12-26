# Unified image architecture

**Status:** greenfield architecture for Feclora before production.

Feclora has not entered production. Current pre-release image formats, manifests, APIs and a separate QCOW2-specific workflow may be replaced. Do not add compatibility shims or migration paths unless a concrete external consumer is identified.

## Core model

Separate four concepts:

1. **Source scope:** whole disk, partition, logical volume or supported volume.
2. **Image representation:** QCOW2 or Partclone + manifest for disks; Partclone + manifest for partitions. RAW is an internal fallback for unsupported partitions and exact disk ranges, not a selectable representation.
3. **Target:** physical block device, partition or virtual-disk file.
4. **Virtualization adaptation:** an optional, integrated stage when materializing a whole-disk image for a virtual machine.

RAW, QCOW2 and Partclone are representations, not separate user workflows. Virtual-disk materialization is an operation on an existing whole-disk image, with optional guest adaptation as part of that same operation. It is not a separate capture format or independent guest-preparation product.

## User workflows

### Create image

One workflow selects source scope and offers compatible representations:

| Source | Representations |
|---|---|
| Whole disk | QCOW2, Partclone + manifest |
| Supported filesystem partition | Partclone + manifest |
| Opaque/unsupported partition | Partclone + manifest with internal RAW fallback |
| Supported Btrfs subvolume | Btrfs send stream, if retained as a distinct source scope |

A whole-disk Partclone image is a Feclora bundle: one manifest, disk-layout metadata and per-partition payloads. It is not one monolithic Partclone stream.

The UI must explain fidelity: Partclone captures filesystem-used blocks and does not preserve free space byte-for-byte. Internal RAW fallback is not a user-selectable format.

### Restore image

One workflow inspects the manifest, validates the selected target and dispatches to the appropriate writer:

- RAW to physical disk: direct block write.
- QCOW2 to physical disk: convert/stream to RAW, then write.
- Partclone bundle to physical disk: recreate layout, then restore each partition with its declared writer.
- Any supported whole-disk image to virtual-disk file: materialize as RAW or QCOW2, optionally adapting the guest OS for virtual hardware.

Do not hide QCOW2 images from physical-disk restore merely because the stored format differs from the target; convert them. Filter only genuinely incompatible targets.

## Canonical manifest

Use one canonical, strictly versioned manifest and typed artifact model for every image set (proposed schema ID: `feclora.image.v1`). Format-specific details belong in typed artifact records, not parallel sidecars.

The manifest records:

- Schema/version, image UUID and creation metadata.
- Source scope, source geometry and provenance.
- Logical/physical sector sizes where known.
- Partition table kind (GPT, DOS/MBR or none), disk ID/GUID and normalized ordered layout.
- For each partition: number, start LBA, sector count/byte length, type, unique ID, name, flags/attributes, filesystem and capture method.
- Typed artifacts with safe relative paths, lengths, checksums, encoding, compression and encryption metadata.
- Explicit captured boot/reserved regions and source ranges not represented by payload artifacts.
- Completeness/fidelity declaration, warnings, tool versions and capture options.

The manifest is descriptive data, never an executable script or authorization to write. Validate schema versions, identifiers, path traversal, duplicate references, overlapping/out-of-bounds ranges, lengths, checksums and supported methods before opening payloads or touching a target. Preserve normalized MBR/GPT metadata and validate binary snapshots; a plain-text partition dump alone is not a fidelity contract.

## Capture strategy

1. Resolve stable source identity, capacity and sector geometry.
2. Obtain a machine-readable partition inventory and validate every range.
3. Capture partition-table, boot-code and required reserved-region metadata.
4. Select a method per partition:
   - Partclone only for a supported filesystem in a safe, consistent state.
   - Raw bytes for opaque/special partitions, unsupported filesystems and structures requiring exact preservation.
5. Record every source range as captured, intentionally omitted or unreadable. Never silently omit gaps, boot areas, post-partition metadata or potentially significant sectors.
6. Ensure source consistency by unmounting/freezing or using a supported snapshot mechanism. Do not claim point-in-time consistency for a changing filesystem without one.
7. Recheck source identity and geometry after capture.
8. Hash every artifact and publish the manifest last through atomic publication.

Examples that may require internal RAW fallback include Windows MSR, BIOS boot partitions, closed LUKS containers and unknown filesystems. Swap may be recreated only under an explicit recorded policy. EFI/FAT may use Partclone when supported and safe.

Partclone images are not sector-identical copies. If exact restoration of gaps, boot areas, hidden data or unpartitioned ranges is required, capture those ranges explicitly as raw artifacts. State the actual fidelity in the manifest and UI.

## Restore planning and safety

Before destructive writes:

- Validate the complete manifest and all artifact digests.
- Authenticate/decrypt and decompress into private staging using the common security pipeline.
- Confirm target type, stable identity, capacity and logical-sector compatibility.
- Reject undersized targets. Larger targets retain trailing unallocated space by default.
- Display exact target identity, source layout and fidelity warnings.
- Require explicit destructive confirmation.

Then recreate validated MBR/GPT layout, restore each partition using its matching Partclone/raw writer, restore captured boot/reserved ranges in a defined order, finalize GPT primary/backup metadata and run format-appropriate checks. Do not compare unused blocks as though a Partclone restore were a sector clone.

Initial scope: whole-disk restore without automatic partition/filesystem resizing. Growth, proportional layout changes and selective partition restore can follow later.

## Virtual-disk materialization and guest adaptation

Any supported whole-disk image can be materialized as a virtual disk:

- RAW: use as RAW virtual disk or convert to QCOW2.
- QCOW2: validate and use directly, or convert to RAW.
- Partclone bundle: reconstruct a sparse RAW staging disk from the manifest and partition payloads, then optionally convert it to QCOW2 with `qemu-img`.

Virtual output must be self-contained. Reject backing files and external QCOW2 data-file dependencies unless Feclora explicitly packages and verifies them.

Guest adaptation is not a separate capture/restore workflow. It is an optional stage inside **materialize virtual disk**, because its purpose is to make the resulting virtual disk suitable for the target virtual hardware. The integrated operation is:

1. Select a whole-disk image and virtual-disk output (RAW or QCOW2).
2. Inspect the guest OS, boot mode, bootloader, storage stack and relevant filesystem/volume configuration.
3. Resolve the target virtual hardware profile, including firmware mode and storage controller.
4. Apply the selected adaptation policy to a private working copy of the materialized disk.
5. Validate the resulting disk and publish it atomically, with a report of detected conditions, changes, warnings and unsupported cases.

Adaptation must be capability-based and OS-specific; do not imply universal Linux or Windows support. Adapters may, where supported and necessary, prepare initramfs contents, enable required storage drivers (including VirtIO where appropriate), adjust bootloader configuration and account for BIOS/UEFI requirements. Network identity/configuration and physical-hardware dependencies must be treated conservatively; do not make broad changes without an explicit, documented policy.

The stored source image and its artifacts are immutable. Never perform guest adaptation in place. If adaptation fails or the guest is unsupported, do not silently label the result ready to boot: preserve the option to materialize an unmodified virtual disk and report why adaptation was skipped or failed.

Keep result states distinct:

- **Materialized:** a structurally valid virtual-disk file was produced.
- **Guest-prepared:** supported adaptation steps completed and were validated.
- **Boot-tested:** the guest actually booted successfully under a specified VM firmware and virtual-hardware configuration.

Conversion, filesystem checks or static inspection alone must never be reported as proof of bootability. Boot testing is a separate verification step and must record the VM configuration and outcome.

Expose adaptation policy as part of the virtual-disk materialization operation (for example, no adaptation versus supported automatic adaptation, with explicit confirmation for risky changes). Do not expose guest preparation as an unrelated standalone utility or require it for ordinary image capture and physical restore.

Keep QCOW2 capture within the standard whole-disk image workflow. Expose virtual-disk materialization, if supported, as an action on an existing whole-disk image.

## Shared implementation

All representations use:

- One manifest parser/validator and image inventory.
- One artifact pipeline for hashing, compression, encryption and staging.
- One atomic publication mechanism.
- One job/progress/cancellation/error model.
- One restore planner and destructive-target confirmation flow.
- Format-specific capture/restore/materialization adapters with explicit capabilities.
- A guest-adaptation interface invoked by virtual-disk materialization, with isolated working-copy semantics and explicit platform capabilities.

Avoid parallel RAW, QCOW2, Partclone and duplicate virtual-disk orchestration implementations where shared orchestration plus adapters suffice.

## Implementation order

1. Inventory all current manifest, capture, restore, repository, GTK, API and virtual-disk conversion call sites; identify pre-release contracts to replace/remove.
2. Implement canonical typed manifest models, strict validation and fixtures for RAW, QCOW2 and Partclone bundles.
3. Build the shared artifact pipeline.
4. Implement RAW, QCOW2 and per-partition Partclone/raw bundle capture adapters.
5. Implement inspection, restore planning, compatibility checks and fidelity reporting.
6. Implement physical restore adapters, including QCOW2-to-RAW.
7. Implement virtual-disk materialization from every supported whole-disk representation.
8. Define the guest-adaptation interface and isolated working-copy pipeline; implement only explicitly supported OS adapters and report unsupported guests without destructive fallback.
9. Unify GTK into one Create Image and one Restore Image workflow; expose virtual-disk materialization and its adaptation policy from a whole-disk image, not as a separate QCOW2 capture flow.
10. Remove superseded pre-release formats, duplicate orchestration and legacy sidecars/APIs after internal callers and tests have moved.

## Acceptance tests

Cover schema validation, path traversal, malformed/overlapping ranges, missing/corrupt artifacts, interrupted publication, source changes during capture, cancellation, writer dispatch, GPT and DOS/MBR, BIOS and UEFI, 512-byte and 4Kn sectors where supported, EFI/FAT, NTFS, ext4, XFS, raw-only special/unknown partitions, encrypted containers, undersized/larger targets, physical restore to disposable block devices and bundle-to-RAW/QCOW2 materialization.

Guest-adaptation tests must verify that the source image remains unchanged, working-copy isolation, capability detection, supported and unsupported OS handling, firmware/controller compatibility checks, failure behavior and accurate change reporting. A QCOW2 structural check or successful conversion does not prove guest boot. Record VM boot acceptance separately for firmware and virtual storage-controller combinations.
