# Whole-disk partition bundle and unified P2V workflow

**Status:** design/implementation contract; not yet an implemented capture or restore capability.

This proposal extends Feclora's existing manifest-backed image engine. It does
not replace schema-v1 images, the current RAW/QCOW2 disk paths, partition
capture, or the legacy P2V sidecar importer.

## Goals

- Add a space-efficient whole-disk image made from per-partition artifacts plus
  the metadata needed to reconstruct the disk layout.
- Reuse the existing artifact, manifest, repository publication, integrity,
  compression, encryption and restore infrastructure wherever its contracts
  permit.
- Let one captured disk image be restored to a physical disk or materialized
  as a virtual disk.
- Treat QCOW2 as an image storage/output format, not as a separate acquisition
  task named P2V.
- Preserve old schema-v1 RAW/QCOW2 images and legacy `.p2v.json` imports.

## Non-goals

- Claiming that a QCOW2 conversion makes an operating system guest-ready.
- Automatically modifying the source OS during capture.
- Supporting every filesystem, RAID, multi-device Btrfs, LVM, Stratis or
  encrypted-storage topology in the first implementation.
- Replacing the existing direct physical-device-to-QCOW2 engine before the
  new image path has equivalent safety and acceptance coverage.

## User-facing model

The intended operator model has three independent choices:

1. **Source scope:** whole disk or one supported existing partition.
2. **Image representation:** whole-disk RAW, whole-disk QCOW2, or a
   whole-disk partition bundle; partition images retain their existing
   Partclone/raw implementation.
3. **Restore target:** an existing physical disk, an existing partition, or a
   virtual-disk file where the selected representation supports it.

The Create Image workflow should offer RAW, QCOW2 and Partclone bundle for a
whole disk. Partclone is not a monolithic whole-disk format: the bundle is a
Feclora image set whose partition payloads are captured independently.
Partclone must never be offered for a partition/filesystem it cannot safely
interpret. Unsupported or opaque partitions require an explicit raw-byte
capture path or a clear refusal.

P2V should no longer be a separate *capture* family. It becomes a virtual
output/restore destination: an existing whole-disk image can be materialized
as RAW or QCOW2. The current direct physical-to-QCOW2 primitive may remain as
an optimized implementation behind the common image workflow until all
capture paths share the same validated image-set contract.

## Proposed manifest evolution

Keep schema-v1 readable and unchanged. Introduce a separately versioned
whole-disk bundle contract (proposed schema identifier
`feclora.disk-bundle.v1`) rather than silently changing the meaning of the
existing `disk-image` artifact.

The bundle manifest must describe:

- Source capacity in bytes, logical and physical sector sizes where known,
  and source device identity as provenance only.
- Partition table kind (GPT, DOS/MBR, or none), disk identifier/GUID, and
  ordered partition entries.
- For each partition: number, start LBA, sector count/byte length, type,
  unique identifier (PARTUUID/GUID where applicable), name, flags/attributes,
  filesystem identification and capture method.
- Each payload artifact's safe relative/basename reference, exact byte length,
  stored digest, encoding, compression, encryption and capture method.
- Explicitly captured boot/reserved regions and a list of source ranges not
  represented by payload artifacts.
- A completeness declaration distinguishing captured data, intentionally
  omitted ranges and unsupported/unreadable ranges.

The manifest is descriptive input to a strict restore planner, not an
executable script and never an authorization to write a target. Reject unknown
critical versions, duplicate partition numbers, overlapping/out-of-bounds
ranges, path traversal, duplicate artifact references, inconsistent lengths,
unsupported capture methods and malformed identifiers.

Do not rely only on a textual `sfdisk --dump` as the complete fidelity
contract. Preserve a normalized, validated partition layout and the required
GPT/MBR/boot metadata. Binary metadata snapshots may be retained as evidence
or recovery material, but restore must validate them before use rather than
blindly writing untrusted metadata.

## Capture policy

1. Revalidate source identity, capacity, sector geometry and capture safety
   immediately before reading.
2. Obtain a machine-readable partition inventory and validate all ranges
   against the source capacity.
3. Capture disk-level metadata needed to recreate the selected partition
   table and boot layout.
4. For each partition, select a supported Partclone implementation only when
   the filesystem and source state meet that tool's requirements.
5. Use raw partition-byte capture for opaque/special partitions where exact
   bytes are required (for example MSR, BIOS boot, closed LUKS containers or
   unknown filesystems), subject to explicit policy and source safety.
6. Do not silently substitute methods. Record the chosen method and reason;
   fail closed if a partition cannot be captured safely.
7. Recheck source identity and geometry after capture. Hash every stored
   artifact and publish the manifest last through the existing atomic image
   publication helper.
8. Keep the source offline/unmounted or otherwise proven quiescent according
   to the filesystem-specific capture contract. A live changing filesystem
   must not be presented as a consistent point-in-time backup.

Partclone images omit free filesystem blocks and are not byte-for-byte copies
of the original partition. A whole-disk bundle therefore cannot promise
sector-identical restoration. Any source ranges outside partitions, gaps,
boot areas, partition-table copies and reserved sectors must either be
captured explicitly or identified as omitted. The UI must show this fidelity
limitation.

## Restore planner and writer

Before any destructive operation:

- Verify the manifest and every artifact digest; authenticate/decrypt and
  decompress into private staging using existing security helpers.
- Confirm the destination is a whole disk, its stable identity, capacity and
  logical-sector compatibility.
- Reject a target too small for the recorded layout. Larger targets retain
  unallocated trailing space by default.
- Display the exact target identity and the bundle's completeness/fidelity
  warnings, then require the existing explicit destructive confirmation.
- Recreate the partition table and partition geometry from validated
  metadata.
- Restore each payload with its matching writer: Partclone for Partclone
  streams, direct byte writer for raw partition artifacts.
- Restore explicitly captured boot/reserved ranges and finalize primary and
  backup GPT metadata in a defined order.
- Run format-appropriate checks. Do not compare unused/free blocks as if a
  Partclone restore were a sector clone.
- Publish operation results and audit details through the existing job and
  operation mechanisms.

The first release should restore only to a whole-disk block device. It should
not resize filesystems or partitions automatically. Proportional restore,
filesystem growth and target-layout adaptation remain separate later work.

## P2V and virtual-disk materialization

Any supported whole-disk image should be eligible for virtual materialization:

- RAW disk image: use directly as RAW virtual disk or convert to QCOW2.
- QCOW2 disk image: validate it and use it as QCOW2, or convert to RAW.
- Partition bundle: reconstruct a sparse RAW staging disk using the manifest's
  layout and per-partition writers, then optionally convert that disk to
  QCOW2 with `qemu-img`.

The virtual output must be self-contained. Reject QCOW2 backing files and
external data-file dependencies unless Feclora explicitly implements and
verifies their inclusion.

**Format conversion is not guest preparation.** A resulting QCOW2 can still
fail to boot because the guest expects different firmware, storage controllers,
drivers, initramfs modules, bootloader configuration or physical hardware.
The initial implementation must state that it performs no guest OS repair.
A later optional guest-preparation phase may operate on a disposable working
copy and report exactly which changes were made. It must never mutate the
stored source image.

The existing direct physical-device-to-QCOW2 implementation and legacy
`.p2v.json` importer remain supported during migration. Legacy sidecars are
compatibility inputs, not the format for newly captured images.

## Compatibility and migration

- Existing schema-v1 RAW and QCOW2 disk images remain readable/restorable.
- Existing schema-v1 partition, LV, Stratis and Btrfs workflows are unchanged.
- Existing repositories may contain both old and new image sets.
- The image browser and repository inventory must identify the new bundle
  explicitly and must not mistake it for a monolithic raw disk artifact.
- Legacy P2V sidecar import/export remains available for old bundles.
- Do not remove the P2V API operation until its callers have been migrated and
  compatibility tests prove the replacement path.

## Delivery sequence

1. Finalize schema, validation rules and representative fixtures.
2. Implement bundle capture with mocked command runners and failure injection.
3. Implement read-only inspection and compatibility/preflight reporting.
4. Implement whole-disk restore planner/writer with destructive-target tests.
5. Add virtual RAW/QCOW2 materialization from all supported whole-disk image
   types, including bundle reconstruction.
6. Integrate the format selector into the existing Create Image workflow.
7. Replace the separate P2V capture choice with virtual output from the common
   image workflow, retaining guest-preparation disclaimers.
8. Update guides, feature matrix, translations and release acceptance.
9. Run the exact repository build/test commands and record CI and disposable
   VM/physical-media acceptance separately.

## Required acceptance matrix

At minimum, test GPT and DOS/MBR; BIOS and UEFI boot layouts; 512-byte and
4Kn logical sectors where supported; EFI/FAT, NTFS, ext4 and XFS; raw-only
special/unknown partitions; encrypted containers; source changes during
capture; interrupted publication; corrupted/missing artifacts; too-small
and larger targets; restore to disposable physical block devices; and
bundle-to-RAW/QCOW2 conversion followed by VM boot tests.

A successful image conversion or QCOW2 structural check is not evidence that
the guest OS boots. Guest boot acceptance must be recorded separately for
firmware and virtual storage-controller combinations.
