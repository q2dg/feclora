---
layout: default
title: Clonezilla workflow mapping
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

# Feclora operator workflows: Clonezilla task mapping

This guide maps common Clonezilla tasks to Feclora's existing GTK4 operator
interface and privileged operation services. Feclora deliberately uses a
single parameter-driven **Operations** form rather than reproducing every
Clonezilla dialog as a separate page. The form changes the relevant fields
when the operation type changes; destructive confirmation and a final review
remain mandatory.

## Boot and first screen

1. Boot the Feclora Live ISO/USB or PXE Live environment.
2. The first GTK screen is **Welcome**: choose the interface language and
   keyboard layout. Apply the keyboard layout, then Continue.
3. GTK runs on tty1. The independent root maintenance shell is available only
   on tty2 through the explicit maintenance action. No operator workflow
   should open a root shell on another VT.
4. Select **Operations** for capture, restore and local cloning; use
   **Repositories**, **Remote jobs**, **Deployments** and **Client jobs** for
   repository and fleet workflows.

The current image and operation engines are not Clonezilla's Partclone image
format. Feclora uses versioned manifests, artifact hashes and its own restore
dispatcher. Clonezilla image directories are not directly interchangeable.

## Local operations

| Requested task | Feclora workflow | Important distinction |
|---|---|---|
| Partition → partition | Operations → Clone partition | Existing partition targets; exact ERASE confirmation; independent geometry and read-back hash checks. |
| Disk → disk | Operations → Clone disk | Direct block copy; no image artifact; destination is overwritten. |
| Disk → multiple local disks | Operations → Clone disk to multiple targets | Batch clone with explicit destination list and per-target checks; each destination is destructive. |
| Partition → image in local partition | Operations → Capture partition; repository = Local | Select a mounted/available local repository on a different partition. The source partition must be offline and safe to read. |
| Disk → image in local partition | Operations → Capture disk; repository = Local | RAW image preserves partition table, boot sectors and unused sectors. Ensure enough repository capacity. |
| Restore partition image from local partition | Operations → Restore partition; repository = Local | Target partition must already exist and be large enough. This does not create a partition table. |

The current GTK local-repository selector refers to Feclora's managed local
repository; it is not a general-purpose picker for an arbitrary mounted local
partition. Therefore, the exact Clonezilla pattern “save image to any other
local partition” is not yet a complete end-user workflow unless that partition
is provisioned as the Feclora repository by the system administrator. Do not
assume that selecting Local automatically discovers or mounts another
partition. Never place the repository on the device being overwritten.

## Remote one-to-one cloning

Both machines boot Feclora Live. Configure network interfaces and Server
identity/trust before creating a job.

1. On the source Server, open **Remote jobs** and create a clone job.
2. Choose target type **disk** or **partition**, select a source that is
   already read-only, and select the receiving Client.
3. On the Client, inspect the job, select a local destination of the same
   type, and approve it using the exact ERASE confirmation.
4. Wait for READY on the Server, review the target and explicitly arm the job.
5. The Client rechecks device identity, geometry and safety before writing.

This supports both partition-to-partition and disk-to-disk remote cloning.
The Server is the source and the Client is the receiver. It is not a
peer-to-peer Clonezilla multicast session. Review
[remote cloning](REMOTE-DISK-CLONE.md) for the trust and source-read-only
requirements.

## Image creation on remote repositories

For either partition or disk capture, configure the destination repository
first in **Repositories**. Supported filesystem-backed remote transports are
SSHFS, NFS and SMB/CIFS; S3-compatible repositories are also available for
supported image-set workflows.

1. Add the remote repository with its server, exported path and protected
   credential references.
2. Test the connection and mount it. Feclora verifies mount identity before
   using it.
3. Open **Operations**, choose Capture partition or Capture disk, select the
   source and remote repository, and set image ID and compression.
4. For supported RAW artifacts, enable **age encryption** and select the
   configured recipient set, or use the supported symmetric passphrase mode.
   Keep private identities outside the image repository.
5. Start capture and wait for manifest publication and SHA-256 metadata.

Age encryption is optional. Current whole-disk QCOW2 capture is a separate
self-contained format and is not age-encrypted by the RAW artifact option.
See [image encryption](IMAGE-ENCRYPTION.md).

## Restore from remote repositories

Single-node partition and disk restore use the same Operations form as local
restore; the difference is the selected repository. Configure and verify the
SSHFS/NFS/SMB repository (or supported S3 repository), select the image and
target, review compatibility and type the exact destructive confirmation.
The image is staged and verified before the target writer starts. Encrypted
artifacts require the corresponding protected age identity or passphrase.

The remote repository is the source of the image data, not a remote Clonezilla
node. The Feclora Live node performs the restore locally.

## Restore to multiple nodes

For multiple Clients, use **Remote jobs** / **Deployments** rather than
repeating a local restore on the Server.

- **Interactive unicast:** define the image and repository, authorize the
  Client cohort, have each Client inspect the job and approve its own local
  destination, then arm the job. Each Client stages and verifies the image
  before using the shared disk/partition restore dispatcher.
- **Multicast image restore:** use the multicast transport for supported
  whole-disk image deployment. Every authorized Client must report READY
  before the single UDPcast transmission begins. The Server distributes the
  manifest over the authenticated control channel; the multicast data plane
  is intended for a trusted isolated network.
- **PXE:** PXE boots the same Feclora Live Client. PXE is a boot method, not
  the image transport. Clients still resolve the configured repository and
  use the same deployment job and restore engine.
- **Unattended:** create and validate a root-owned, single-use answer/profile
  with explicit automatic start policy, authorized Client list, image and
  repository IDs, stable per-Client WWN/serial target bindings, expiry and
  destructive authorization. PXE or ISO Live clients consume the same
  deployment contract. The current shared-answer unattended workflow is
  narrower than interactive deployment; consult
  [PXE unattended restore](PXE-UNATTENDED.md) and
  [unattended restore](UNATTENDED-RESTORE.md).

Partition multicast/unattended support must not be inferred from whole-disk
multicast support. The shared unattended answer-file path is currently
whole-disk oriented; interactive unicast has a broader dispatcher but still
requires the selected job schema and target type to support the operation.
Check the [feature matrix](FEATURE-MATRIX.md) for the exact target/transport
combinations implemented on the current revision.
Never treat test-double coverage as physical network acceptance.

## P2V: physical disk to QCOW2

P2V is available from **Operations → Capture virtual QCOW2 disk (P2V)**.
Select the physical source disk, a destination image repository and an image
identifier. Feclora uses qemu-img conversion to create a self-contained QCOW2
disk artifact with manifest metadata. This is a disk-level conversion, not a
guest-aware migration: it does not install virtio drivers, repair initramfs,
rewrite bootloader configuration or guarantee BIOS/UEFI compatibility.
Keep the physical source unchanged and validate the resulting VM in an
isolated QEMU/KVM environment before production use.

## Recover individual files from an image

Use **Images** to inspect an image and its partition layout, then use the
partition-image browser/extraction action where the image type and filesystem
are supported. The privileged API exposes bounded partition-image browsing
and extraction; it does not mount arbitrary untrusted image contents as a
general-purpose filesystem. Extraction is limited to supported filesystem
types and safe relative paths. If a desired file is not available through the
browser, restore the image to a disposable virtual disk and mount that disk
read-only in a separate recovery environment.

## Safety and verification checklist

- Confirm source and destination by model, size and stable identifiers, not
  only /dev/sdX names.
- Never write to the source device. Remote physical cloning requires the
  source to be marked read-only before job creation.
- Check that the destination is not mounted, busy, held by device-mapper or
  backing the running Live system.
- Treat every interrupted destructive operation as a partially modified
  destination; there is no rollback.
- Verify the manifest, artifact digest, post-write result and boot/application
  behaviour independently.
- For multicast, use a trusted isolated network; UDPcast payloads do not
  provide confidentiality or peer authentication.

## Capability status

The mapping above describes existing Feclora subsystems and their intended
operator paths; it is not a claim that every Clonezilla scenario has identical
semantics. In particular, remote physical cloning, multicast image restore,
PXE unattended whole-disk restore, partition image handling and local batch
clone have different capability boundaries. The live
[feature and compatibility matrix](FEATURE-MATRIX.md) is authoritative for
implementation and acceptance status.
