---
layout: default
title: Whole-disk capture
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

# Whole-disk capture

**Status: implemented in GTK.**

![Illustrative mockup of the capture source-selection wizard]({{ '/assets/mockups/capture-wizard.svg' | relative_url }})

*Illustrative mockup — not a screenshot. Sample devices and capacities are fictional.*


Whole-disk capture offers QCOW2 for a complete virtual-disk image or Partclone + manifest for a partition-aware image set. RAW is not a selectable format; it is an automatic fallback when no usable partition layout/bundle plan exists.

The GTK whole-disk capture workflow also offers QCOW2 through
`feclora.storage.qcow2_disk_capture.capture_qcow2_disk`. It converts the source
disk into a self-contained QCOW2 artifact and publishes the same partition-
table metadata and manifest-backed image set. Partclone + manifest payloads support optional gzip/xz/zstd/lz4 compression. QCOW2 does not use separate compression; when the operator explicitly enables age encryption, the QCOW2 payload and partition-table metadata are encrypted before publication.

The GTK workflow also offers a **Partclone bundle** format. The bundle is
still one whole-disk image with one v1 manifest: each supported partition is
captured with its matching Partclone executable, unsupported or unidentified
partitions fall back to RAW, a runtime Partclone failure retries that partition
as RAW, and every gap or region outside a partition is stored as an exact
byte-range RAW artifact. If no usable partition table or complete bundle plan
exists, Feclora captures the entire disk as one RAW image. The manifest records the normalized
partition layout and byte ranges, and validation requires those artifacts to
cover the source disk exactly once with no gaps or overlaps. Compression and
age encryption are applied to each payload artifact before manifest-last
publication.

Bundle restore first verifies every stored payload, decrypts and decompresses
it into private local staging, and reconstructs a complete RAW disk image.
Partclone payloads are materialized into partition-sized staging files; RAW
partition payloads and exact boot-area ranges are placed at their recorded
offsets. Only after the complete RAW image has been assembled does the existing
whole-disk restore path write it to the selected target and perform read-back
verification. The target is not touched if artifact verification, decryption,
decompression or bundle materialization fails.

The Partclone + manifest path captures supported partitions separately and uses exact-range RAW reads for partition-table surroundings, gaps and unsupported filesystems. RAW is never a manually selectable whole-disk format. In addition to per-partition and exact-range fallback, a complete RAW disk image is captured automatically when no usable partition layout/bundle plan exists. Compression
may be none, gzip, xz, zstd or lz4. zstd and lz4 use the installed system
executables; the selected compression level is recorded in the manifest.

Disk geometry and partition-table type are read from `lsblk`; table contents
come from `sfdisk --dump`. If no table is reported, an explanatory metadata
artifact is written and the manifest records `none`. Unknown table types are
preserved as `unknown`.

All payloads are staged in a private directory. The manifest is validated
before publication. Payload artifacts are hard-linked into the repository,
then the manifest is published last as the commit marker. If publication
fails, names created by this transaction are removed. Existing files are
never replaced.

This implementation is read-only with respect to the source device. It checks
mounted/busy/root-backed sources and revalidates before reading. The GTK Operations wizard shows byte-based progress and supports cancellation; a cancelled capture removes its staging data and does not publish a manifest. Publication fsyncs each staged file and repository directory entry in order,
with the manifest linked and fsynced only after every payload. After a power
loss, readers therefore ignore any incomplete set that lacks its manifest;
crash-left orphan payload files may require manual cleanup and are never
replaced automatically.
