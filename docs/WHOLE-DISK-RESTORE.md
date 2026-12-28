---
layout: default
title: Whole-disk restore
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">

# Whole-disk restore

**Status: implemented in GTK.**

Feclora restores a verified RAW or QCOW2 whole-disk image to a whole-disk
block device. The destination is overwritten. A restore is not reversible
and an interruption can leave the destination partially written.

When age encryption was explicitly selected during capture, RAW and QCOW2 artifacts are authenticated and decrypted using the same operator-supplied symmetric passphrase. Recipient keys and identity files are not supported. When encryption was disabled, no passphrase is required. Compression, where supported, precedes encryption. QCOW2 remains a self-contained virtual-disk container inside the artifact. Restore requires `qemu-img` and temporary local space for both the stored QCOW2 file and its expanded RAW image.

![Illustrative mockup of the destination review screen]({{ '/assets/mockups/restore-wizard.svg' | relative_url }})

<em>Illustrative mockup — not a screenshot. Device names, image IDs and capacities are fictional.</em>

## Before you start

- Confirm that the image manifest belongs to the intended source disk.
- Confirm that the complete artifact is present in the selected repository.
- Identify a destination disk whose contents may be destroyed.
- Compare model, capacity and stable identifiers such as WWN or serial; do
  not rely on a transient `/dev/sdX` name alone.
- The destination must be at least as large as the source image and use the
  same logical sector size.
- Enter the operation's symmetric age passphrase only when the manifest identifies encrypted artifacts. Unencrypted images require no passphrase. Decryption is staged in a private Live temporary directory; there is no identity-file or recipient fallback.
- For QCOW2, ensure `qemu-img` is installed and the temporary filesystem has
  at least the stored artifact size plus the virtual disk size and 64 MiB free.

Never use a production disk as a test target.

## GTK procedure

1. Open **Operations** and choose whole-disk restore.
2. Select the repository containing the image.
3. Select the disk image by its image ID and inspect its source size, logical
   sector size, partition-table type, format, compression and encryption metadata.
4. Select the destination disk. Re-check its model, capacity and identity.
5. Review the preflight result. Feclora rejects a target that is not a whole
   writable disk, is smaller than the image, has a different logical sector
   size, or fails the target-safety checks.
6. Read the destructive warning and type the exact confirmation requested:
   `ERASE /dev/DEVICE`, using the destination path displayed by GTK.
7. Start the operation. Do not disconnect the target or power off the system
   while the write and read-back verification are running.
8. Wait for the terminal result. A successful operation includes an
   independent read-back of the restored byte range and SHA-256 comparison.
9. If the destination is larger and the source uses GPT, Feclora relocates
   the backup GPT header to the end of the target and verifies the GPT
   structures. Additional capacity remains unallocated.

## What Feclora verifies

Before writing, the engine loads and validates the versioned disk manifest
and requires exactly one `disk-image` artifact.

For RAW artifacts, it:
- opens the repository and artifact without following symlinks;
- checks the stored artifact byte count and SHA-256 against the manifest;
- requires the operation's secret phrase and authenticates/decrypts the age artifact before decoding;
- fully decodes the compressed stream and checks that its byte count equals
  the source disk size;
- checks destination type, capacity, logical sector size, writability and
  safety; and
- revalidates destination identity and safety immediately before the first
  write.

After writing, both paths use the normal guarded restore engine: it revalidates
the destination immediately before writing, streams the source-sized byte
range, and reads it back to compare size and SHA-256.

For QCOW2 specifically, Feclora verifies the stored artifact size and SHA-256,
checks its format and virtual capacity with `qemu-img info`, rejects backing
files, external data files and encrypted QCOW2 images, runs `qemu-img check`,
then converts the image to a private RAW staging file with `qemu-img convert`.
The staged RAW image is passed to the normal restore path. The QCOW2 staging
area therefore needs room for the stored artifact, the full virtual disk and
64 MiB of overhead. QCOW2 does not use separate compression. Optional age encryption is applied to the stored QCOW2 artifact through the same symmetric envelope as RAW and Partclone payloads.

The image manifest records byte count and SHA-256, but is not digitally
signed. Integrity checking detects changes to the stored payload only when the
expected manifest itself is trusted. Feclora does not sign manifests or
authenticate their publisher; protect the repository and use a provider/access
path whose trust properties match the deployment's security requirements.

## Failure and recovery

A failed, cancelled or interrupted restore can leave the destination partly
or fully overwritten. Feclora does not roll back the write and does not
automatically resume it. Treat the target as untrusted, inspect the operation
journal and device identity, and repeat the restore only after a new explicit
review.

A wrong secret phrase fails age authentication
before the destination writer starts. Keep key material out of screenshots,
logs and documentation.

## Scope and limitations

- Whole-disk restore accepts manifest-backed RAW and self-contained QCOW2 disk-image artifacts. QCOW2 restore requires `qemu-img` and substantial temporary local space.
- The standard restore destination must be equal to or larger than the source.
  Smaller-disk restore is a separate GTK proportional workflow, limited to
  supported GPT layouts whose final partition uses ext2/3/4 or NTFS.
- Extra capacity is not automatically assigned to a partition or filesystem.
- A larger GPT target requires `sgdisk` for backup-header relocation and
  verification.
- Mockups and automated tests are not evidence of a successful restore on
  physical hardware. Maintainer release acceptance is tracked separately.
