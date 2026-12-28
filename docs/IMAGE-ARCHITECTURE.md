# Disk and partition image architecture

**Scope:** local and remote creation, storage, inspection, restore and file recovery for whole-disk and partition images. QCOW2 is an optional whole-disk representation, not a separate primary workflow.

## Canonical user model

- **Partition image:** Partclone image plus a manifest. If Partclone cannot safely handle the filesystem or partition type, capture the partition as RAW and record that representation in the manifest.
- **Disk image:** one manifest plus ordered partition/layout metadata and per-partition payloads. Use Partclone where supported and RAW for unsupported partitions or exact ranges that Partclone cannot represent. If the Partclone bundle cannot faithfully represent the source, permit a complete RAW disk image. QCOW2 is an optional whole-disk output.
- **RAW is a fallback, not the normal selectable format.** The UI should explain when the engine selects it and why.
- **Encryption:** optional symmetric age encryption by passphrase only. It applies to every stored image payload, including QCOW2. Never create age identities, recipient lists or key-management workflows.

## Create image

One assistant asks for source scope, destination repository and image options.

| Source | Stored representation |
|---|---|
| Partition with supported filesystem | Partclone + manifest |
| Partition unsupported by Partclone | RAW + manifest |
| Whole disk | Partclone bundle + manifest |
| Whole disk where a faithful Partclone bundle cannot be produced | Complete RAW + manifest |
| Whole disk, when explicitly selected | QCOW2 |

**Fallback behavior:** unsupported partitions and exact unallocated ranges are stored as RAW artifacts inside the Partclone bundle. If Partclone fails at runtime for an individual partition, Feclora retries that partition as RAW. If the disk has no usable partition table or a complete bundle cannot be planned, the existing full-disk RAW capture engine is used. If the RAW retry also fails, capture aborts without publishing a partial image.

A disk Partclone image is a bundle, not a single monolithic Partclone stream. The manifest is authoritative for partition order, source geometry, layout, artifact role, lengths, checksums, compression and encryption metadata. A standalone partition manifest describes one partition and does not invent a partition table.

Partclone captures filesystem-used blocks; it is not a byte-for-byte sector clone. When exact fidelity is required, preserve boot areas, partition tables, gaps, reserved sectors and other significant ranges as explicit RAW artifacts. Do not silently omit unreadable or unsupported ranges.

## Manifest and publication

Use the current versioned ImageManifest model. It records:

- Image ID, image type, source size and logical sector size.
- Partition table kind and ordered partition geometry where applicable.
- Each artifact's safe relative filename, role, format, compression, size, SHA-256 digest, partition association and optional encryption metadata.
- Source filesystem and other required writer metadata.

The manifest is descriptive data, never an executable script or authorization to write. Reject unsafe paths, duplicate artifact references, invalid geometry, missing payloads, size mismatches and digest failures before restore or extraction.

Publish payloads first and the manifest last. Use atomic publication so an interrupted capture cannot appear as a complete image. Keep the source image immutable. S3-compatible repositories group each image under `<repository-prefix>/<image_id>/`, with `<image_id>.manifest.json`, the optional `<image_id>.answer.json` PXE sidecar, and all referenced artifacts as siblings.

## Restore

Use one restore assistant for local and remote destinations. Inspect and validate the manifest before showing compatible targets. Before writing:

1. Verify the manifest and every required artifact.
2. Obtain the optional age passphrase through the operation-scoped volatile handoff; do not store it in the manifest, answer file or repository configuration.
3. Validate destination type, stable identity, capacity and sector compatibility.
4. Show the exact destination and destructive effect.
5. Require explicit confirmation for interactive restores; unattended restores require an explicitly scoped answer file and stable target binding.

Restore the partition table and disk artifacts in manifest order. For QCOW2-to-physical restore, validate the QCOW2 container and stream/convert it to the target block device. Never claim that a Partclone restore is sector-identical.

## Storage and transport

The image repository may be a local mounted partition or a remote repository
accessed through WebDAV/WebDAVS, SSHFS, NFS, SMB/CIFS or S3. HTTP(S) is also a
read-only image origin for restore and extraction. Repository choice is
independent of the image representation. For local operations, configure the
Live node that accesses the repository. For coordinated restore, only the
coordinator accesses the remote origin; Clients receive the verified image
over the selected TCP/UDPcast data plane. Offer DHCP or static IPv4 address,
prefix/netmask, gateway and DNS on each node that must access a remote service.

For remote Live-to-Live clone and restore, configure each node's own network. PXE is a boot method, not an image format or data transport. The PXE answer service is HTTP-only by design; do not add HTTPS or TLS client authentication to that endpoint.

## Encryption contract

Age encryption is symmetric passphrase-only and opt-in. Compression, where supported, precedes encryption. QCOW2's internal container format is not a substitute for encryption. An unencrypted image must not prompt for a passphrase; an encrypted image must not be inspected, restored or extracted without a supplied passphrase.

## File recovery

Browse images read-only. Expose partition contents only after manifest/artifact verification and any required decryption. Extract only explicitly selected paths, preserving safe path handling and refusing traversal, device nodes and unsafe filesystem objects. The browser is shared by disk and standalone partition images; do not build a second extraction engine.

## Explicit non-goals

- Age recipient identities or asymmetric key distribution.
- A separate QCOW2 capture/restore wizard.
- Treating a partition image as a whole-disk image or vice versa.
- Claiming byte-identical restoration from Partclone payloads.
