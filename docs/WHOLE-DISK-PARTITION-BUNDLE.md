# Unified image architecture: disk, partition and virtual-machine workflows

**Status:** greenfield architecture contract for Feclora's pre-production image subsystem.

Feclora has not entered production. The implementation may therefore replace
its current image manifests, image-set layout, capture/restore APIs and
separate P2V workflow. Do not add compatibility shims or migration paths for
the current pre-release formats unless a concrete external consumer is
identified.

The objective is one coherent image model and one capture/restore pipeline,
with format-specific readers and writers behind it.

## 1. Architectural principles

Separate four concepts that must not be conflated:

1. **Source scope:** whole disk, partition, logical volume or supported volume.
2. **Image representation:** how the source is encoded and stored.
3. **Target:** physical block device, partition or virtual-disk file.
4. **Guest preparation:** optional OS-level adaptation for a virtual machine.

RAW, QCOW2 and Partclone are representations/encoding strategies, not separate
user workflows. P2V is not a capture format: it is materializing a disk image
as a virtual disk, optionally followed by guest preparation.

Use one versioned manifest contract for all image sets. Format-specific
payload metadata belongs in typed artifact records, not in unrelated sidecar
formats.

## 2. User-facing workflows

### Create image

One workflow asks for source scope and then offers valid representations:

| Source | Available representations |
|---|---|
| Whole disk | RAW, QCOW2, Partclone bundle |
| Supported filesystem partition | Partclone, RAW |
| Opaque/unsupported partition | RAW only |
| Supported Btrfs subvolume | Btrfs send stream, if retained as a distinct source scope |

The Partclone whole-disk representation is a Feclora bundle: one manifest,
disk-layout metadata, and per-partition payloads. It is not a single Partclone
stream containing a whole disk.

The UI must explain the fidelity distinction: RAW is sector-oriented; a
Partclone payload captures filesystem-used blocks and does not preserve free
space byte-for-byte. The bundle must explicitly account for sectors and
regions not represented by partition payloads.

### Restore image

One workflow inspects the manifest, detects the representation, checks the
selected target and dispatches to the matching writer:

- RAW to physical disk: direct block write.
- QCOW2 to physical disk: convert/stream to RAW, then write.
- Partclone bundle to physical disk: recreate layout, then restore each
  partition using its declared writer.
- Any supported whole-disk image to virtual-disk file: materialize as RAW or
  QCOW2.

The UI should filter only genuinely incompatible targets. QCOW2 is not
inherently incompatible with a physical disk; it is converted before writing.
Never silently hide a valid image merely because its stored representation
differs from the target medium.

## 3. One manifest and artifact model

Define a new clean manifest schema, for example
`feclora.image.v1`. Since there is no production data to preserve, this is the
canonical first schema, not a migration from the current pre-release
manifests.

The top-level manifest should include:

- Schema identifier and version.
- Image UUID and creation metadata.
- Source scope and source geometry/provenance.
- Disk logical and physical sector sizes where known.
- Partition table kind (GPT, DOS/MBR, or none), disk identifier/GUID and
  normalized ordered partition layout.
- Typed artifact records with safe relative paths, lengths, checksums,
  encoding, compression, encryption and capture method.
- Explicit captured boot/reserved regions and source ranges not represented
  by payload artifacts.
- Completeness/fidelity declaration and warnings.
- Tool versions and capture options needed for reproducibility.

For each partition record:

- Partition number, start LBA, sector count and byte length.
- Partition type, unique ID/PARTUUID, name, flags and attributes.
- Filesystem identification and capture method.
- Artifact references and whether the payload is Partclone or raw bytes.

The manifest is data, never an executable script or authorization to write.
Validate schema versions, identifiers, path traversal, duplicate references,
overlapping/out-of-bounds ranges, lengths, checksums and supported methods
before opening payloads or touching a target.

Prefer normalized metadata generated from a machine-readable partition
inventory. Retain raw MBR/GPT metadata snapshots where needed, but validate
them and define exact write ordering. A textual partition dump alone is not a
complete fidelity contract.

## 4. Capture strategy

1. Resolve and record stable source identity, capacity and sector geometry.
2. Obtain a machine-readable inventory and validate every partition/range.
3. Capture partition-table, boot-code and required reserved-region metadata.
4. Choose a capture method per partition:
   - Partclone only for a supported filesystem in a safe, consistent state.
   - Raw bytes for opaque/special partitions, unsupported filesystems and
     structures that must be preserved exactly.
5. Record every source range as captured, intentionally omitted or unreadable.
   Do not silently omit gaps, boot areas, post-partition metadata or other
   potentially significant sectors.
6. Ensure source consistency: unmount/freeze or use an explicitly supported
   snapshot mechanism. Do not claim point-in-time consistency for a changing
   filesystem without such a mechanism.
7. Recheck source identity and geometry after capture.
8. Hash each artifact and publish the manifest last using atomic publication.

Examples of partitions that may require raw capture include Windows MSR,
BIOS boot partitions, closed LUKS containers and unknown filesystems. Swap may
be recreated only if the manifest explicitly records that policy and no
required data is lost. EFI/FAT may use Partclone when supported and safe.

Partclone images are not sector-identical copies. If exact restoration of
unpartitioned ranges, gaps, boot sectors or hidden data is required, capture
those ranges explicitly as raw artifacts. The manifest must state the
resulting fidelity; the UI must not describe a mixed bundle as a full
sector-by-sector clone.

## 5. Restore planning and safety

Before any destructive write:

- Validate the complete manifest and all artifact digests.
- Authenticate/decrypt and decompress artifacts into private staging using
  Feclora's common security pipeline.
- Confirm target type, stable identity, capacity and logical-sector
  compatibility.
- Reject undersized targets. Larger targets retain trailing unallocated space
  by default.
- Show the exact target identity, source layout and fidelity warnings.
- Require explicit destructive confirmation using the existing safety
  mechanism.

Then:

1. Recreate the validated MBR/GPT layout.
2. Restore each partition with the matching Partclone or raw writer.
3. Restore explicitly captured boot/reserved ranges in a defined order.
4. Finalize and verify primary/backup GPT structures.
5. Run filesystem-appropriate checks. Do not compare unused blocks as though
   a Partclone restore were a sector clone.
6. Record operation results and audit details.

Initial scope: restore whole-disk images to whole-disk block devices without
automatic partition/filesystem resizing. Growth, proportional layout changes
and selective partition restore can be later capabilities.

## 6. P2V is virtual materialization, not a capture family

Any supported whole-disk image can be materialized as a virtual disk:

- RAW: use as RAW virtual disk or convert to QCOW2.
- QCOW2: validate and use directly, or convert to RAW for a physical target.
- Partclone bundle: reconstruct a sparse RAW staging disk from the manifest
  and partition payloads, then optionally convert it to QCOW2 with
  `qemu-img`.

The virtual output must be self-contained. Reject backing files and external
QCOW2 data-file dependencies unless Feclora explicitly packages and verifies
them.

Remove the separate P2V capture workflow and its legacy sidecar contract.
Expose virtual output as a destination/action on a captured whole-disk image.

### Guest preparation is a separate, optional phase

QCOW2 conversion alone does not make an OS bootable in a VM. Firmware mode,
bootloader, storage controller, VirtIO drivers, initramfs modules, network
configuration and physical-hardware dependencies may all affect boot.

The initial virtual-materialization feature must clearly report that it
converts the disk but does not repair or adapt the guest OS. A later guest
preparation feature may operate on a disposable working copy, report every
change, and never mutate the stored source image. BIOS/UEFI and controller
selection must be explicit and validated.

## 7. Common infrastructure

All representations should share:

- One manifest parser/validator and image inventory model.
- One artifact pipeline for hashing, compression, encryption and staging.
- One atomic publication mechanism.
- One job/progress/cancellation/error-reporting model.
- One restore planner and destructive-target confirmation flow.
- Format-specific capture and restore adapters with explicit capabilities.

Avoid maintaining parallel RAW, QCOW2, Partclone and P2V orchestration
implementations where a shared pipeline with adapters is sufficient.

## 8. Implementation sequence

1. **Inventory current code:** identify all image manifest, capture, restore,
   repository, UI, API and P2V call sites. Decide which pre-release contracts
   will be replaced or removed.
2. **Define canonical schema:** implement typed models, strict validation and
   fixtures for RAW, QCOW2 and Partclone bundles.
3. **Build common artifact pipeline:** checksums, compression, encryption,
   staging and atomic publication.
4. **Implement capture adapters:** RAW, QCOW2 and per-partition Partclone/raw
   bundle capture.
5. **Implement inspection and restore planning:** read-only validation,
   compatibility matrix, capacity checks and fidelity reporting.
6. **Implement physical restore adapters:** RAW, QCOW2-to-RAW and
   Partclone-bundle restore.
7. **Implement virtual materialization:** each whole-disk representation to
   RAW/QCOW2; reject external dependencies.
8. **Unify GTK workflows:** one Create Image and one Restore Image experience;
   expose virtual-disk output from the image, not a separate P2V capture path.
9. **Remove superseded pre-release code:** old manifest formats, duplicate
   orchestration and P2V sidecars/APIs, after all internal callers and tests
   have moved to the canonical contract.
10. **Guest-preparation follow-up:** design separately with disposable-copy
    semantics and explicit platform support.

## 9. Required tests and acceptance

Automated tests must cover schema validation, path traversal, malformed and
overlapping ranges, missing/corrupt artifacts, interrupted publication,
source changes during capture, cancellation and all writer dispatch paths.

The integration matrix must include GPT and DOS/MBR; BIOS and UEFI; 512-byte
and 4Kn logical sectors where supported; EFI/FAT, NTFS, ext4 and XFS; raw-only
special/unknown partitions; encrypted containers; too-small and larger
targets; physical restore to disposable block devices; and bundle-to-RAW/QCOW2
materialization.

A QCOW2 structural check or successful format conversion is not evidence that
the guest OS boots. Record VM boot acceptance separately for firmware and
virtual storage-controller combinations.
