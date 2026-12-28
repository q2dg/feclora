# Unattended restore from ISO or PXE

![Illustrative PXE and unattended answer workflow]({{ '/assets/mockups/pxe-workflow.svg' | relative_url }})

*Illustrative mockup — not a screenshot. It distinguishes the normal interactive Live path from the explicitly configured answer-file path.*

## Shared answer sources and local selection

This document describes the shared schema-v2 DeploymentJob answer path.
The coordinator publishes the answer over HTTP for PXE and network retrieval.
The operator may also select a copy of that same JSON from a local partition
or USB device; that explicit selection joins the same coordinated job and does
not create a local restore profile. Feclora stores no local restore profiles.

Restore offers two explicit ways to join a shared deployment: download its
answer over the configured HTTP endpoint, or select the same JSON answer from
a local partition. For the local path, the operator chooses a detected
partition, Feclora mounts it read-only with nosuid,nodev,noexec only when it
was not already mounted, and opens a file chooser at that mountpoint. Cancelling
releases only a mount created by this selection; a pre-existing mount is never
unmounted. Invalid answer files do not start a Client job and can be replaced
by another selection. No local restore profiles are stored. Keep credentials
and age passphrases out of the document. The PXE answer endpoint remains plain
HTTP by design.

## One Live system, one restore path

Feclora ISO and PXE boot the same Fedora Live image. The Feclora PXE
Server is a single deployment component that includes DHCP, Caddy and the
services needed to publish Live boot assets and unattended answer files.
DHCP and Caddy are not external infrastructure in this architecture.

The PXE Server serves the Live kernel, initramfs and squashfs and publishes
the JSON answer file through Caddy. It does not mount repositories, proxy
image data or execute restoration. The Live Client retains its local operation
journal and may send best-effort operational telemetry to the Server; those
reports are not authenticated proof of a restore result.

The canonical remote deployment definition is a schema-v2 DeploymentJob
JSON document. Interactive ISO/Live jobs and unattended shared-answer jobs
use this same contract. The schema keeps boot method and
data transport as separate concepts: `boot_method` describes how the Live
system started, while `transport` describes how image data is delivered.
The shared schema-v2 answer path submits each Client to the same persistent
DeploymentJob runtime over plain TCP, regardless of whether Live started from
USB/ISO or PXE. It supports whole-disk and partition image restore over automatic, unicast or multicast transport. Automatic uses TCP for one Client; for multiple Clients it uses UDPcast only after every Client confirms a live multicast probe, otherwise it falls back to bounded TCP streams. One restore job targets the same selected cohort through one shared DeploymentJob.
Disk targets bind WWN/serial; partition targets bind the parent disk WWN
and/or serial plus the partition-table PARTUUID. A partition must already
exist on the selected parent disk; unattended restore never creates or
resizes partitions. With unicast, each Client receives an independent plain TCP payload stream. With multicast, all Clients receive the same UDPcast artifact stream.
PXE is only an optional way to boot Live and locate the same shared answer file.

- ISO/Live: the operator selects the Server network interface and configures
  each Client's network before joining a deployment.
- PXE: DHCP configures the Client network during boot, represented by
  network_interface: "auto". The iPXE handoff supplies the job-specific HTTP
  answer URL and the Client MAC used for authorization and stable target
  lookup.

Only the shared schema-v2 `DeploymentJob` answer is supported. Schema-v1 job documents are rejected; there is no legacy restore adapter or alternate answer parser. Unattended jobs use `start_policy: "automatic"`, explicit destructive confirmation, non-PXE jobs use an explicit Client list and stable target bindings; unattended PXE jobs use dynamic admission and select exactly one compatible internal whole disk locally.
The same JSON is downloaded by all clients; each client selects its own entry
from `target_bindings`. The boot method does not select the data transport or
a separate answer-file format. The ISO/Client deployment form can
import that same JSON from a local file, HTTP(S), a configured mounted
filesystem repository, S3, or SCP using a saved SSH key and pinned known_hosts.
Remote documents are downloaded with a 64 KiB bound and validated on the
Server before their fields are populated in the form; the operator must review
the resulting job before creating it.

After the data has been staged and verified, the unicast or UDPcast multicast Client runtime,
the interactive Client runtime and the PXE Live adapter all call the same
manifest-backed restore dispatcher at
feclora/deployment/restore_execution.py. Boot admission, target selection
and transfer remain mode-specific; the disk/partition/logical-volume restore
engines and their post-write verification are shared.

The PXE iPXE handoff passes its job-scoped answer URL directly to the Live
service. A generic ISO boot never discovers an answer from DHCP and remains in
the normal interactive Feclora session; selecting a local answer file is an
explicit operator action in the Restore workflow. Both sources validate the
same shared DeploymentJob contract and use the coordinator address and port
embedded in that JSON, so the USB path does not require the operator to enter
network coordinates.

## Caddy answer URL

The job-scoped publication remains:

http://<caddy-ipv4>:<port>/answers/<job-uuid>/answer.json

The stable Caddy locator is used only by the explicit PXE/iPXE unattended
handoff. DHCP option 224 may still be advertised for PXE boot discovery, but
a generic ISO client ignores it and remains interactive. The answer URL is a
public locator, not a client credential.

The downloader rejects redirects, bounds the response to 64 KiB, and
validates the JSON before starting any storage operation. The answer endpoint
must be reachable from the Live environment over the configured network.

## Answer contents and destructive authorization

The answer is one declarative schema-v2 DeploymentJob JSON document shared by
the entire client group. It describes the restore operation, image ID, managed
repository ID, authorized client MAC list, a per-client stable target identity
(WWN and/or serial for disks; parent WWN/serial plus PARTUUID for partitions)
in `target_bindings`, and explicit destructive-start flags. The current job
schema-v2 DeploymentJob remains a declarative job document. When published through
an optional `<image_id>.answer.json` sidecar, an outer schema-v1 envelope binds
it to the exact manifest bytes with SHA-256. The coordinator validates this
binding for HTTP(S) origins and selected managed filesystem/S3 repositories
before publication. It must not
contain shell commands, arbitrary executable arguments, device paths,
passwords, private keys, bearer tokens or per-client identity material.

The target is resolved against the current block-device inventory. Exactly
one whole disk must match for disk restore; for partition restore exactly one
parent disk and one existing child partition must match. PARTUUID is matched
only among partitions of that parent. Parent and partition identity are
checked again immediately before the first write. Ambiguous or missing targets
fail closed. Image
artifacts are checked against manifest size and SHA-256 metadata and the
restore engine performs its configured post-write verification.

For unattended multi-client restore, the Server publishes **one answer document for the
whole Client cohort**. Every Client consumes the same JSON, resolves its own
stable target binding by MAC, and joins the same DeploymentJob over plain TCP.
After the readiness policy is met, the Server sends an independent plain TCP unicast
stream to each Client. Concurrency is bounded, and one receiver failure does
not cancel transfers to its peers. Each Client reports its own terminal result.

Client is READY. Each Client stages and verifies the artifacts before its local
restore dispatcher writes to the bound disk.

Because the answer authorizes destructive writes, only publish it after
reviewing the target and image. The current answer transport is plain HTTP:
the deployment explicitly trusts its configured Caddy network and does not
provide cryptographic authentication or encryption for this endpoint. Do not
expose the answer endpoint to untrusted networks.

## Repository access

For coordinated restore, the coordinator alone accesses the image repository
or HTTP(S) origin. It verifies/stages the image and distributes it to Clients
over UDPcast or bounded TCP. Clients never mount the restore origin and never
receive its credentials. The answer contains the job's image/repository
reference, not repository credentials. The PXE HTTP service publishes boot
assets and the shared answer only; it is not an image-payload relay. For
remote image creation the architecture is different: the capturing Client
writes directly to its configured repository, while the coordinator carries
control messages only.

## Current implementation status

- [x] PXE boots the same Fedora Live kernel, initramfs and squashfs as the ISO.
- [x] Explicit PXE/iPXE unattended handoff downloads the bounded, validated Caddy answer; generic ISO boot remains interactive.
- [x] Explicit PXE unattended handoff uses the shared Live answer-fetch service and parser; DHCP option 224 is not an implicit ISO restore command.
- [x] Persist the coordinator IPv4 address and control port in automatic DeploymentJobs and use those values when a Client joins.
- [x] Integrate the operator-selected USB/partition answer-file flow in Restore, including temporary read-only mounting and ownership-aware unmount on cancellation.
- [x] Whole-disk restore resolves WWN/serial, rechecks the target before writing
      and uses Feclora's verified disk restore engine.
- [x] Partition restore resolves parent WWN/serial plus PARTUUID, rejects
      ambiguous/missing partitions, rechecks both identities before writing
      and uses the existing verified partition restore engine.
- [x] Discover a unique image answer sidecar automatically at PXE Server
      startup by scanning configured managed filesystem and S3 repositories.
      The coordinator validates its exact manifest SHA-256 and repository
      binding, then publishes before DHCP starts. Zero or multiple candidates
      leave PXE interactive; partial scans and invalid sidecars fail startup.
- [ ] Validate explicit iPXE answer handoff on physical BIOS/UEFI clients and verify that generic ISO boots remain interactive.
- [x] Resolve and verify the selected image repository on the coordinator
      through the SSHFS, NFS, SMB/CIFS, WebDAV/WebDAVS and S3 managers; Clients
      do not access restore-origin repositories.
- [x] Use one schema-v2 DeploymentJob contract for interactive and unattended jobs, independent of ISO/USB or PXE boot.
- [x] Route unattended shared-answer unicast and interactive plain TCP
      restores through the shared manifest-backed restore dispatcher.
- [x] Reject retired standalone schema-v2 answers and use only the shared DeploymentJob contract.
- [ ] Run physical ISO/PXE acceptance with DHCP, repository credentials,
      target ambiguity/swap, interruption and post-write verification.

Automated Python tests, including GTK UI interaction tests, run in GitHub
Actions. These tests do not replace acceptance on real PXE firmware, physical
NICs, repositories and block devices; no physical-device deployment has been
claimed as tested.
