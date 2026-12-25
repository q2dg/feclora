---
layout: default
title: Clonezilla workflow mapping
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

# Feclora operator workflows: Clonezilla task mapping

Feclora uses one parameter-driven **Operations** form for local capture,
restore and cloning, and dedicated **Repositories**, **Remote jobs**,
**Deployments**, **Client jobs** and **Images** sections for network and
recovery workflows. The form changes its fields according to the selected
operation. Destructive operations always require a final review and explicit
authorization.

## Boot and first screen

1. Boot the Feclora Live ISO/USB or PXE Live environment.
2. The first GTK screen is **Welcome**. Select the interface language and
   keyboard layout. **Apply keyboard** changes Linux virtual consoles; **Continue**
   configures the Weston/Wayland layout and restarts the graphical session.
   Both selections are stored only under `/run` and reset on the next boot.
3. GTK runs on tty1. The independent root maintenance shell is available only
   on tty2 through the explicit maintenance action. tty3–tty6 have no getty
   or kmsconvt login service.
4. Select **Operations** for local capture, restore and clone; use
   **Repositories** to inspect storage; use **Remote jobs**, **Deployments**
   and **Client jobs** for network workflows; use **Images** for verification,
   partition inspection and file extraction.

Feclora does not use Clonezilla's Partclone image-directory format. It uses
versioned manifests, artifact hashes and its own restore dispatcher.
Clonezilla image directories are not directly interchangeable.

## Local operations

| Requested task | Operator flow | Preconditions and behavior |
|---|---|---|
| Partition → partition | Operations → Clone partition | Select existing source and destination partitions; type the exact ERASE confirmation. Geometry and post-write read-back are checked. |
| Disk → disk | Operations → Clone disk | Direct block copy; no intermediate image. Destination is overwritten. |
| Disk → multiple local disks | Operations → Clone disk to multiple targets | Select each destination explicitly. Targets are processed sequentially and independently; a failed target does not undo earlier successful clones. |
| Partition → image on another local partition | Repositories → select a mounted local repository; Operations → Capture partition | Local repositories are discovered from already-mounted, supported filesystem partitions and bound to filesystem UUID and major:minor identity. The repository must not reside on the source device. |
| Disk → image on another local partition | Repositories → select a mounted local repository; Operations → Capture disk | Same repository rules. RAW preserves the disk byte stream and partition-table metadata. QCOW2 is a normal manifest-backed whole-disk image representation; it is not a separate P2V-only format and currently does not support age encryption or outer compression. |
| Restore partition image from local storage | Operations → Restore partition | The target partition must already exist and be large enough. This does not create or resize a partition table. |

Local repository discovery is intentionally conservative: it does not mount
arbitrary devices on demand. A candidate must already be mounted as a
supported filesystem partition, with its UUID and kernel major:minor identity
verified. Feclora creates a private `.feclora/images` directory on that
filesystem when needed. Never put the repository on a device being
overwritten.

## Remote one-to-one cloning

Both machines boot Feclora Live. Configure networking and Server identity
before creating a job. The Server is the source; the Client is the receiver.

1. On the Server, open **Remote jobs**, create a clone job and choose the
   device type: **partition** or **disk**.
2. Select a source that is already read-only and explicitly authorize it.
3. On the Client, inspect the job, select a local destination of the same
   device type and approve it with the exact ERASE confirmation.
4. Wait for READY on the Server, review the target and explicitly arm the job.
5. The Client rechecks device identity, geometry, capacity and safety before
   writing. The stream is bounded and verified with SHA-256 and receiver
   read-back.

This implements both partition-to-partition and disk-to-disk remote cloning.
The source must already report RO=1; Feclora does not silently change its
write-protection state. This is a Server-to-Client unicast workflow, not a
peer-to-peer multicast session. See [remote cloning](REMOTE-DISK-CLONE.md).

## Image creation on local or remote repositories

For partition or disk capture, first select a writable repository in
**Repositories**. Supported filesystem-backed remote transports are SSHFS,
NFS and SMB/CIFS. S3-compatible repositories are available for the supported
image-set workflows.

1. Add/configure the repository and its protected credentials in
   **Repositories**.
2. Test the connection and mount it. Feclora verifies the mount identity
   before using it.
3. Open **Operations**, choose Capture partition or Capture disk, select the
   source, repository, image ID and compression.
4. For compatible RAW/Partclone artifacts, optionally enable **age encryption**
   with the configured recipient set. The one-time passphrase option is limited
   to whole-disk RAW capture. QCOW2 currently cannot be age-encrypted or externally compressed.
5. Start capture. The worker publishes the manifest after the artifacts have
   been written and their SHA-256 metadata recorded.

Compression is applied before age encryption. Private age identities remain
outside the image repository. QCOW2 disk artifacts are self-contained and do
not accept separate compression or age encryption. See
[image encryption](IMAGE-ENCRYPTION.md).

## Restore from local or remote repositories

For a single node, use **Operations → Restore partition** or
**Operations → Restore disk**. Select the local or mounted remote repository,
image and destination. The application previews relevant compatibility and
capacity information, verifies the image and requires the exact destructive
confirmation. Encrypted artifacts are authenticated/decrypted into private
staging before the target writer starts.

A remote repository is the source of the image data; the Live node performs
the restore locally. SSHFS, NFS and SMB/CIFS repositories are mounted and
identity-verified before use. S3 image sets use the S3 repository adapter and
its staging workflow.

## Restore to multiple nodes

Use **Remote jobs / Deployments**, not repeated local restores on the Server.

- **Interactive unicast:** define the image and repository, authorize the
  Client cohort, and have each Client inspect the job and approve its own
  local destination. The Server arms the job after the required READY gate.
  Disk and partition targets are dispatched through the shared restore
  execution path when the job and image types match.
- **Multicast:** supported disk and partition image restores use UDPcast for
  the data plane. Every authorized Client selects and approves its own
  existing local target and reports READY before transmission. The manifest
  is delivered over the authenticated Server control channel; received
  artifacts are staged and verified before the local restore dispatcher
  writes them. Partition targets must already exist; Feclora does not create
  or resize them.
- **PXE:** PXE boots the same Feclora Live Client as ISO/USB. PXE is a boot
  method, not the image transport. Clients use the same deployment job,
  repository managers and restore engines.
- **Unattended:** the shared schema-v1 DeploymentJob answer supports whole-disk
  and existing-partition restore. Disk targets bind to WWN/serial; partition
  targets bind to the parent disk's WWN/serial plus the existing partition's
  PARTUUID. Automatic-start policy, explicit destructive authorization,
  authorized Clients, expiry and replay protection are required. The older
  schema-v2 compatibility path remains whole-disk only. Local restore profiles
  are a separate mechanism and currently cover whole-disk restore only.

The multicast payload is not encrypted by UDPcast itself. Age can protect
supported image artifacts; otherwise use a trusted, isolated network.
UDPcast does not provide per-datagram peer authentication. See
[UDPcast multicast](UDPCAST-MULTICAST.md),
[PXE unattended restore](PXE-UNATTENDED.md) and
[unattended restore](UNATTENDED-RESTORE.md).

## P2V: physical disk to QCOW2

The canonical image path is **Operations → Create image → Capture disk** with
**QCOW2** selected. It creates a self-contained, manifest-backed whole-disk
image using the ordinary repository and publication pipeline. QCOW2 capture is
not guest-aware: it does not install VirtIO drivers, repair initramfs, rewrite
bootloader configuration or guarantee BIOS/UEFI compatibility. Keep the
physical source unchanged and validate the resulting VM in an isolated
QEMU/KVM environment before production use.

A separate legacy **Capture virtual QCOW2 disk (P2V)** operation is still
present in the current GTK/API implementation. It writes a `.qcow2` file and
`.p2v.json` sidecar, not a canonical image manifest, and does not support age
encryption. Such legacy bundles must be imported before using the ordinary
manifest-backed restore workflow. This duplicate path is pending retirement
under the [unified image architecture](IMAGE-ARCHITECTURE.html).

Neither path currently performs guest adaptation. QCOW2 backing files,
external data-file dependencies, outer compression and age encryption are
rejected by the canonical QCOW2 image path.

## Recover individual files from an image

Open **Images**, select a verified whole-disk RAW/QCOW2 image and inspect its
partition table. Select a supported partition to browse its filesystem
read-only, navigate directories and download individual regular files. The
browser enforces safe relative paths, does not follow symbolic links and
limits each download to 16 MiB.

The browser also opens standalone partition-image manifests directly:
RAW partition bytes are inspected as a filesystem image, while Partclone
streams are reconstructed into private RAW staging before read-only inspection.
It does not expose LVM, LUKS mappings or multi-device Btrfs as browsable
filesystems. If a file is not available through the browser, restore the image
to a disposable virtual disk and mount it read-only in a separate recovery
environment.

## Safety and verification checklist

- Confirm source and destination by model, size and stable identifiers, not
  only `/dev/sdX` names.
- Never write to the source device. Remote physical cloning requires the
  source to be marked read-only before job creation.
- Check that the destination is not mounted, busy, held by device-mapper or
  backing the running Live system.
- Treat every interrupted destructive operation as a partially modified
  destination; there is no rollback.
- Verify the manifest, artifact digest, post-write result and
  boot/application behavior independently.
- For multicast, use a trusted isolated network; UDPcast payloads do not
  provide confidentiality or peer authentication.

## Capability status

This mapping describes Feclora's implemented subsystems and their intended
operator paths; it does not claim that every Clonezilla scenario has identical
semantics. In particular, interactive partition multicast, schema-v1
unattended disk/partition restore and the legacy schema-v2 whole-disk answer
have different support boundaries. The
[feature and compatibility matrix](FEATURE-MATRIX.md) and the dedicated
workflow documents are authoritative for implementation and acceptance
status. Automated tests do not replace physical-media, real-network,
multi-Client, BIOS/UEFI or PXE operator acceptance.
