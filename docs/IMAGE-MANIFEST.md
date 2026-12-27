# Image manifest schema v1

Feclora publishes an image as one or more artifact files plus a validated
`manifest.json`. The manifest describes the captured source and stored bytes.
It is not an executable restore plan and never authorizes a target write.

## Image types and current capture support

| Manifest image type | Meaning | Capture status | Restore status |
|---|---|---|---|
| `disk` | Complete block-device image plus partition-table metadata | Implemented in local GTK workflow as QCOW2, Partclone + manifest with RAW fallback, or complete RAW fallback when no usable partition layout/bundle plan exists | Implemented for an existing whole-disk target; QCOW2 and Partclone + manifest sets are verified and materialized into private RAW staging before writing |
| `partition` | One existing partition, captured as Partclone + manifest with automatic internal RAW fallback | Implemented in local GTK workflow as Partclone + manifest; requires current storage inventory | Implemented for an existing partition target; QCOW2 is restricted to whole-disk artifacts |
| `logical_volume` | One active LVM logical volume in a healthy VG | Implemented in local GTK workflow for uniquely identified, non-hidden, non-snapshot LVs | Implemented into an existing active, unmounted linear or thin LV after topology, identity, capacity and sector-size preflight; no LVM objects are created or resized |
| `stratis_filesystem` | Filesystem data from one existing Stratis XFS filesystem | Implemented in local GTK workflow; requires complete Stratis metadata and `partclone.xfs` | Implemented into a distinct, pre-created, active and unmounted Stratis XFS filesystem; no pool/filesystem provisioning or resize |

These are **image source types/layers**, not repository types. A repository is
the explicitly selected local or remote destination holding the image files.
SSHFS, NFS and SMB/CIFS are remote filesystem transports; S3 is an object-storage transport;
LVM, LUKS2 and Btrfs describe the source storage being imaged.

## Storage-layer scope

The optional `storage` object records the planner's view of the source layer,
byte scope and dependencies. It is provenance, not a command to activate,
unlock, mount, snapshot, format or modify storage.

- **LVM logical volume:** the current capture path accepts an active LV whose
  path and kernel major/minor identity resolve uniquely, whose size is known,
  and whose VG/PV topology is healthy. Hidden and snapshot LVs are excluded.
  The resulting `logical_volume` image is a byte image of that LV, not a
  self-contained backup of the VG, PV metadata or all VG members. Restore is
  implemented only into an already existing active, unmounted linear or thin
  LV. Preflight revalidates the target's VG/PV health, kernel identity,
  capacity, logical sector size, mount state and snapshot relationships;
  thin-pool health and estimated free capacity are checked as well. The
  capacity estimate is not a reservation against concurrent LVM activity.
  Restore writes the image bytes into the LV and verifies the result (raw
  read-back or a filesystem-specific Partclone check). It does not create,
  activate, resize or otherwise provision LVM objects, and it does not back up
  VG/PV metadata or dependent LVs.
- **LUKS2 container:** partition capture can record raw encrypted-container
  bytes only when `cryptsetup` verifies a version-2 header and UUID. The
  captured bytes include the LUKS2 header/keyslots; passphrases and recovery
  keys are never captured. LUKS1 and unknown/unverified headers fail closed
  for this capture path.
- **Btrfs:** supported single-device Btrfs partitions can be captured as
  filesystem/block-device images. The manifest records the filesystem UUID
  and verified device count; restore requires a single-device count and one
  matching complete-filesystem dependency before any writer starts. The image
  must represent the complete filesystem on one supported source device. Read-only inventory now records Data/Metadata/
  System allocation profiles (for example `single` or `DUP`) for filesystems
  that are already mounted; it does not mount sources or alter the filesystem.
  Profile inventory is observational. Subvolume UUIDs, when present, are provenance only.
- **Stratis XFS filesystem:** a dedicated local workflow captures the
  filesystem data from an existing active, unmounted Stratis XFS filesystem.
  Capture requires complete pool/filesystem names and UUIDs, matching logical
  and block-device capacities, and `partclone.xfs`; raw fallback is disabled.
  The manifest records pool/filesystem provenance and one external
  `stratis_pool` dependency. Restore is limited to a distinct, pre-created,
  active and unmounted Stratis XFS filesystem. It revalidates pool and
  filesystem identity, kernel device identity, logical capacity and sector
  size, and performs an XFS read-only consistency check. It does not create
  pools/filesystems, resize the target, capture pool metadata or image backing
  devices. Physical pool free space is not treated as filesystem logical
  capacity. Live Stratis media acceptance remains an operator task.

A raw LUKS2 partition image can be restored through the ordinary partition
restore path as bytes to an existing compatible partition. That operation
does not provision encryption, unlock the result, or manage keys. 

## Schema fields and artifact roles

The validator supports `image_type` values `disk`, `partition`,
`logical_volume` and `stratis_filesystem`. Source capacity and logical sector
size are recorded; logical-volume and Stratis filesystem manifests use
`partition_table: "none"` and require storage provenance.

Artifact roles include:

- `partition-table`: GTK partition-table metadata (not a block image).
- `disk-metadata`: descriptive source metadata.
- `boot-area`: raw boot-area bytes where explicitly captured.
- `disk-image`: raw whole-disk stream or QCOW2 virtual-disk container.
- `partition-image`: a Partclone stream or an internal RAW fallback for exactly one partition.
- `logical-volume-image`: Partclone stream or raw LV byte stream; valid only
  for `logical_volume` manifests and requires storage metadata.
- `stratis-filesystem-image`: Partclone XFS stream; valid only for
  `stratis_filesystem` manifests and requires Stratis pool/filesystem metadata.

For whole-disk capture, the manifest may describe a QCOW2 `disk-image`, one complete RAW `disk-image`, or a Partclone + manifest set. A Partclone disk set contains one `partition-image` artifact for each partition, plus exact-range RAW artifacts for disk regions outside partitions. Supported partitions use Partclone; unsupported partitions and runtime Partclone failures use per-partition RAW fallback. If no usable partition layout or complete bundle plan exists, capture falls back to one complete RAW disk image. The recorded partition layout and byte ranges must cover the source disk exactly once, with no gaps or overlaps. QCOW2 is available only for whole-disk capture. New partition capture always produces one `partition-image` artifact in Partclone format when supported, otherwise RAW; RAW is never a selectable format. Partition artifacts are restricted to Partclone or internal RAW fallback; QCOW2 is valid only for a whole-disk `disk-image` artifact.
QCOW2 payloads are not compressed internally by Feclora. When the operator enables age encryption, the QCOW2 container is stored inside the standard age artifact envelope; when encryption is disabled, it is stored unencrypted. The manifest's `source_size_bytes` is the QCOW2 virtual capacity, not the stored file length.
Restore verifies the stored digest, rejects backing or external data-file
dependencies before structural checking, checks the virtual capacity, and
converts to a private RAW staging file before using the normal whole-disk
or partition writer as appropriate. The temporary filesystem needs free space for the stored QCOW2 file,
the full RAW virtual capacity and a small safety margin. No guest driver,
initramfs or firmware repair is performed.

Each artifact records a safe basename, role, encoding, compression,
encryption, stored byte length and SHA-256 digest. Partition-image and
logical-volume-image artifacts may also record a recognized filesystem type.
The LV manifest requires exactly one `logical-volume-image` artifact and no
other artifact role.

The optional `storage` object has its own schema version and validates
capture scope, source layer, supported LUKS/LVM/Btrfs identifiers (including
the positive Btrfs device count) and a restricted dependency list. Unknown fields, invalid types, incompatible
scopes and unsupported dependency kinds are rejected. Disk and partition image types may omit the optional `storage` provenance object when the source is an ordinary block device; LVM and Stratis image types require it. Btrfs partition capture is restricted to current single-device topology and records the relevant storage provenance.

## Integrity and encryption

SHA-256 covers the exact stored artifact bytes. Compression is applied before age encryption when the operator has explicitly enabled encryption. If encryption is disabled, artifacts remain unencrypted and are verified/decompressed directly. For encrypted artifacts, restore verifies the stored size/digest first, then authenticates/decrypts into private staging before decompression or target writes. The manifest identifies encryption per artifact.

SHA-256 digests in the manifest detect artifact corruption relative to the recorded metadata. They do not authenticate the publisher. The manifest is repository metadata protected by transport authentication and repository access controls.

Repository publication uses the manifest as its visibility marker. This is
not a general crash-recovery transaction across arbitrary filesystems. Do not
treat orphaned artifacts without a manifest as a complete image set.
