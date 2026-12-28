---
layout: default
title: Feature scope and compatibility
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

# Feature scope and compatibility

This page is the concise operator-facing summary of supported workflows and
important limits. It is not a release certificate: implementation, automated
tests and real-machine acceptance are separate states.

Status terminology used throughout the project:
- **Implemented** means the code path exists.
- **Automated** means the named software checks pass on the exact commit.
- **Operator validation** means a real-machine, firmware, physical-media or
  external-service procedure has been completed and its evidence recorded.

Maintainers should use
[feature traceability](FEATURE-TRACEABILITY.md) for source-to-test mapping,
[build and validation](BUILD.md) for software checks, and
[maintainer acceptance](MAINTAINER-ACCEPTANCE.md) for physical and network
evidence.

## Supported workflows

| Area | Supported scope | Detailed procedure or contract |
|---|---|---|
| Whole-disk imaging | Capture and restore QCOW2 or Partclone bundles with a manifest; RAW fallback is used where the bundle plan cannot safely represent the source. | [Capture](WHOLE-DISK-CAPTURE.md) · [Restore](WHOLE-DISK-RESTORE.md) · [Image formats](IMAGE-MANIFEST.md) |
| Partition imaging | Capture and restore existing partitions using Partclone or RAW manifest-backed images. A partition restore does not create a partition table. | [Partition capture](PARTITION-CAPTURE.md) · [Partition restore](PARTITION-RESTORE.md) |
| Local cloning | Disk-to-disk, partition-to-partition and sequential disk-to-multiple-disk cloning with per-target checks and outcomes. | [Local clone guide](GUIDE-LOCAL-DISK-CLONE.md) |
| Remote deployment | Coordinated Server/Client jobs, automatic transport negotiation (bounded TCP or probed UDPcast multicast), explicit unicast/multicast overrides, client readiness and explicit Server arming. | [Setup](DEPLOYMENT-SETUP.md) · [Control protocol](DEPLOYMENT-CONTROL.md) · [Job schema](DEPLOYMENT-JOB.md) |
| PXE | Interactive Live enrollment and unattended answer-file restore are distinct flows. Unattended PXE currently targets whole disks only. The coordinator automatically discovers a unique manifest-bound answer sidecar across configured managed filesystem and S3 repositories before DHCP starts; zero or multiple candidates leave the boot interactive. Admission is bounded; interactive Clients require local target selection and explicit approval. | [PXE procedures](PXE-UNATTENDED.md) |
| Repositories | Local mounted filesystems, WebDAV/WebDAVS, SSHFS, NFS, SMB/CIFS and S3-compatible storage. HTTP/HTTPS is supported as a read-only image origin for restore and extraction. In coordinated restore, the coordinator alone accesses the origin. | [Repository setup](REMOTE-REPOSITORIES.md) |
| Storage layers | Read-only topology and guarded workflows for supported LVM, LUKS2, Btrfs and Stratis objects. | [Storage inventory](STORAGE-INVENTORY.md) · [Btrfs streams](BTRFS-SUBVOLUME-SEND-RECEIVE.md) |
| Recovery | ddrescue-based degraded-disk acquisition and a separate recovery ISO workflow with guarded restore dispatch. | [Recovery ISO](RECOVERY-ISO.md) |
| Image inspection | Read-only browsing and extraction from supported manifest-backed disk and partition images. | [Image architecture](IMAGE-ARCHITECTURE.md) |
| Integrity and encryption | SHA-256 artifact verification; optional symmetric age passphrase encryption for supported formats and operations. | [Encryption contract](IMAGE-ENCRYPTION.md) |
| Proportional restore | Guarded whole-disk GPT restore to a smaller destination when the supported final partition can be reduced safely. | [Proportional restore](STAGED-PROPORTIONAL-SHRINK.md) |

## Important limits

- **Live persistence:** the default Live session is ephemeral. Local queues,
  journals and runtime configuration do not survive a reboot. Store images and
  other durable data in an explicitly selected repository.
- **Transport security:** PXE answer delivery uses plain HTTP; the deployment
  control and unicast data channels use plain TCP. Use an isolated, trusted
  deployment network. UDPcast is an optional multicast restore data plane,
  not a replacement for the control channel.
- **Image formats:** QCOW2 is a whole-disk format. Partition images use
  Partclone or RAW manifest-backed artifacts. Do not treat arbitrary files or
  legacy sidecars as current image sets.
- **Filesystem-aware operations:** Partclone support depends on the installed
  utility and filesystem checker. Unsupported or unknown capture layouts use
  explicit RAW fallback where available; this does not imply support for
  filesystem resizing.
- **Proportional restore:** shrinking is limited to the supported final
  ext2/3/4 or NTFS partition in a GPT disk image. It does not resize the source
  disk or modify the repository artifact.
- **Image browser:** browsing is read-only. LVM/LUKS mappings and multi-device
  Btrfs layouts are outside the browser's supported scope; individual-file
  extraction has a 16 MiB limit.
- **Btrfs:** subvolume send/receive is a separate filesystem-backed workflow.
  It does not provision filesystems or reconcile multi-device block layouts.
- **Acceptance:** passing software tests does not prove BIOS/UEFI boot,
  physical-media safety, or interoperability with live external services.
  Those checks require the owner-run procedures in
  [maintainer acceptance](MAINTAINER-ACCEPTANCE.md).

## Development and verification

- [Feature traceability](FEATURE-TRACEABILITY.md) maps maintained capabilities
  to implementation and automated-test locations.
- [Build and validation](BUILD.md) describes host prerequisites, static checks,
  automated tests and ISO creation.
- [Acceptance tests](ACCEPTANCE-TESTS.md) is the detailed disposable-hardware
  and remote-service runbook.
- [Roadmap](ROADMAP.md) records remaining engineering work only.
