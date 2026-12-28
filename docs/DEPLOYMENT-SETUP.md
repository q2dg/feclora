---
layout: default
title: Configuring Server and Client deployment modes
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

# Configuring Server and Client deployment modes

![Illustrative mockup of the Feclora Server and Client deployment workflow]({{ '/assets/mockups/network-deployment.svg' | relative_url }})

*Illustrative mockup — not a screenshot. The topology, addresses and readiness states are fictional; the actual workflow and its limits are described below.*

Feclora's deployment runtime is opt-in. PXE services and the deployment
control listener do not start automatically at boot. Deployment control and
unicast payloads use plain TCP: Feclora does not generate or require a CA,
certificates or private keys.

**Network requirement:** use a dedicated, isolated deployment network or VLAN.
The control protocol is neither encrypted nor authenticated. A device able to
reach or intercept the deployment network can observe or alter job traffic,
spoof a reported MAC address, or interfere with a restore. Do not expose the
deployment control port to an untrusted or shared network.

## Filesystem preparation

Feclora creates the Server configuration and repository directories during
initial setup. They must remain root-owned and private. Runtime configuration
files must be root-owned regular files with mode 0600; symlinks are rejected.
No CA private key, Server private key or TLS certificate is created or copied
to the ISO, Server or Clients.

## Server configuration

The Server creates `/etc/feclora/deployment-server.json` when no configuration
exists. Its schema is version 2:

```json
{
  "schema_version": 2,
  "bind_address": "192.0.2.10",
  "port": 9443,
  "repository": "/var/lib/feclora/images"
}
```

Replace the example address and repository path with the selected Server
interface address and the intended image repository. The bind address must
match the IPv4 address selected in Server mode.

The Server writes a private hash-chained job journal under
`/var/lib/feclora/deployments`. On startup, verified journals reconstruct
the last job and Client states for operator review. This is audit-only
recovery: live sessions are not recreated and destructive jobs are never
resumed automatically.

For an interrupted job, inspect every Client and destination disk out of band,
then use the explicit operator reconciliation action and type exactly
`RECONCILE <job-UUID>`. This appends a durable `operator_reconciled` event and
closes the journal as failed, not successful. It does not retry, roll back,
resume, or access any block device.

## Client configuration

Install `/etc/feclora/deployment-client.json` on each Client. Its schema is
version 2:

```json
{
  "schema_version": 2,
  "host": "192.0.2.10",
  "port": 9443,
  "mac_address": "52:54:00:12:34:56",
  "repository": "/var/lib/feclora/images"
}
```

The MAC address is an operational identifier used for deduplication and
status tracking only. It is not a credential and does not authenticate the
Client. The configuration is root-owned and mode 0600.

## Server and Client operation

The Server UI creates one-client unicast save jobs or multi-client restore
jobs and displays the job UUID. Clients connect to the configured Server
address and report their MAC address. The Server tracks connected, READY,
running and terminal states by that reported address.

Restore offers unicast (one independent plain TCP stream per Client with
bounded server-side concurrency) or multicast (one UDPcast stream shared by
READY Clients), with per-Client result tracking. Multicast payloads use UDPcast;
their manifests and control messages arrive over the plain TCP control channel.
The Server listener opens TCP/9443 only on the selected interface in Feclora's
temporary firewalld zone. The listener and temporary firewall rules are
removed when the job UI exits.

For a multi-Client restore, the GTK job form can select either the local Server
image repository or a mounted, verified SSHFS/NFS/SMB repository. The Server
resolves the managed repository ID, validates the manifest and each artifact's
exact size and SHA-256 digest, and sends bounded streams to Clients. Each
Client verifies the received artifact digest before restore and verifies its
destination by read-back. A failed receiver does not stop transfers to peers.
Keep the repository mounted until all Client terminal results have been
collected.

Optional age image encryption remains an artifact-level feature. The operator
enters one operation-scoped passphrase, which is delivered to Clients over
the same plain TCP control connection. It is not encrypted in transit; use
this feature only on the isolated, trusted deployment network. The passphrase
is never embedded in the answer JSON or deployment journal.

## PXE Live and unattended answer workflow

The embedded PXE stack boots the same Fedora Live kernel, initramfs and
squashfs used by the Feclora ISO. The interactive PXE entry opens the normal
Live GTK interface; operators do not need to boot the ISO manually.

The PXE Server uses HTTP for boot assets and answer files. The persistent
deployment control listener uses plain TCP. Image payloads use unicast TCP or
UDPcast multicast according to the job. No certificate bootstrap or trust
provisioning is part of this workflow.

## Scope and safety limits

The PXE answer is declarative data, not shell code. It identifies the image,
managed repository ID and restore parameters. The Server validates it before
publication; the Live Client validates it before use. During coordinated
restore, the coordinator alone uses its protected repository credentials and
reads the image origin; Clients receive the verified image through the
coordinator's TCP/UDPcast data plane. For remote image creation, the capturing
Client uses its own protected repository credentials. No repository
credentials are placed in the answer file.

A reported MAC address, job UUID, HTTP download or successful TCP connection
does not authenticate a machine. The PXE admission ledger is an operational
limit, not a security boundary; MAC spoofing is not prevented. The network
operator must ensure the deployment VLAN contains only intended equipment.

A progress checkpoint is an audit record, not a recovery cursor. After a
Server process or host restart, Feclora does not reconnect the old Client
session, continue a transfer, or resume disk I/O. Operators must inspect every
Client and destination device and reconcile the interrupted job before
creating a new one. A partially written destination remains potentially
unusable.

## GTK walkthrough and screenshots

Illustrations may be real screenshots from a version-matched build or clearly
labeled mockups. Mockups must not be presented as runtime evidence; follow the
[screenshot and mockup policy](assets/screenshots/README.md).
