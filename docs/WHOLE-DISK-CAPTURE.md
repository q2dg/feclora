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


`feclora.storage.disk_capture.capture_disk` creates a raw whole-disk image,
an `sfdisk --dump` partition-table artifact, and a validated v1 manifest.

The GTK whole-disk capture workflow also offers QCOW2 through
`feclora.storage.qcow2_disk_capture.capture_qcow2_disk`. It converts the source
disk into a self-contained QCOW2 artifact and publishes the same partition-
table metadata and manifest-backed image set. RAW remains the path with
optional gzip/xz/zstd/lz4 compression and age encryption; QCOW2 is stored
without separate compression or age encryption.

The whole disk is captured with generic `dd if=DEVICE bs=4M status=none`.
This deliberately does not use Partclone: Partclone is filesystem-aware and
is used for individual supported partitions, while a raw disk stream preserves
partition tables, boot sectors, gaps and all remaining sectors. Compression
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
mounted/busy/root-backed sources and revalidates before reading. The GTK Operations wizard shows byte-based progress and supports cancellation; a cancelled capture removes its staging data and does not publish a manifest. Power-loss recovery for a crash
between individual hard-link operations remains pending. The manifest-last convention lets readers
ignore incomplete image sets without a manifest.
