---
layout: default
title: PXE Live and unattended answer files
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

![Illustrative PXE boot workflow]({{ '/assets/mockups/pxe-workflow.svg' | relative_url }})

*Illustrative mockup — not a screenshot. Interactive Live boot and unattended answer execution are separate paths.*


# PXE Live and unattended answer files

## Intended operating model

For the common PXE answer-file contract, see
[UNATTENDED-RESTORE.md](UNATTENDED-RESTORE.md).

PXE is a network boot method for the **same Feclora Fedora Live environment**
used by the ISO. It is not a separate thin client, installer, or per-machine
provisioning workflow. The default `boot.ipxe` starts that Live environment
directly in interactive mode; it does not display a menu or launch a restore.
The answer-file handoff described below is a separate, explicitly configured
unattended path.

## Selecting interactive or unattended PXE for a client

The normal DHCP/iPXE boot file is `boot.ipxe`. It starts the ordinary Live
session with `feclora.pxe_mode=interactive`; it never discovers a job from
DHCP option 224. Publishing an answer does not silently change that default.

When a PXE DeploymentJob is published with `boot_method: "pxe"`, the backend
also publishes the job-scoped unattended iPXE entry and returns its URL as
`boot_script_url`. The GTK publication result displays this URL. It points to
`unattended-answer.ipxe`, which asks the Server to admit the iPXE client's
reported MAC and then chains the job-specific boot script. That script passes
the job UUID, client MAC and answer URL to the Live kernel command line.

To make only the intended Clients unattended, configure the DHCP boot-file
selection (DHCP option 67 / boot filename) by MAC reservation so that those
Clients receive the published `boot_script_url`. Keep all other Clients on
the normal `boot.ipxe` URL. An iPXE client can alternatively chain the
published URL from its own startup script. Do not assign the unattended entry
globally unless every PXE client in that boot domain is meant to join this
deployment.

The generated Feclora dnsmasq profile currently advertises the same normal
`boot.ipxe` URL to every iPXE client; it does not yet generate per-MAC
unattended boot-file rules. Therefore per-client automatic selection requires
a MAC-specific rule in the authoritative DHCP service or a client-side iPXE
chain. In ProxyDHCP mode, this selection belongs to the authoritative DHCP
service. If no such rule/chain is configured, the client remains interactive.

## Shared unattended answer for ISO and PXE Live

Unattended execution uses one schema-v1 DeploymentJob JSON, but boot admission is explicit: PXE unattended mode receives a job-scoped URL through the iPXE kernel handoff; generic ISO/USB boots remain interactive and never infer a restore from DHCP. A local answer-file selection from the Restore workflow is a separate explicit operator action. `boot_method` describes how Live started; restore image delivery may use unicast or multicast. One restore job may authorize multiple Clients and carries a stable target binding for each.

- `boot_method: iso` is the default for USB/ISO Live; `boot_method: pxe` is used only when iPXE starts Live directly.
- `network_interface` names the Server interface for ISO/USB workflows; PXE uses `auto` because DHCP already configured Live networking.
- `start_policy: automatic` and `confirm_destructive: true` explicitly opt in to unattended execution. This policy is not reserved for PXE.
- authorized_clients lists the expected client MAC addresses. MAC addresses are operational selectors, not authentication credentials.
- target_bindings maps every client MAC to a stable disk WWN and/or serial number. The client checks that binding before restore and revalidates the disk identity immediately before writing.
- repository_id references a repository already configured on the Live client; credentials are never embedded in the JSON.

The Live answer downloader submits schema-v1 jobs to the persistent authenticated
Client runtime rather than restoring directly. Each Client resolves its own
local disk WWN/serial binding or parent-disk WWN/serial plus partition PARTUUID,
then independently receives the image over an plain TCP unicast
session. One shared DeploymentJob coordinates the cohort; the Server bounds
concurrent transfers and records progress and terminal outcomes per Client.
A Client failure does not cancel the other transfers. PXE is only an optional
Live boot transport; generic ISO/USB boot never discovers an answer from DHCP.
The Server uses the selected restore transport: a per-Client unicast stream or one shared UDPcast multicast stream.

PXE administration remains contextual to remote/deployment workflows and does not add a fifth home-screen task. The GTK Server/PXE controls expose service validation/start/stop and answer publication/revocation. The Remote Jobs workflow creates or imports the shared schema-v1 `DeploymentJob`; publication validates that exact object before exposing it as a bounded HTTP answer. There is one supported answer contract: schema-v1 `DeploymentJob`. The retired schema-v2 answer format is rejected, not migrated or accepted as a compatibility fallback. Disk bindings use WWN/serial; partition bindings use the parent disk WWN/serial plus PARTUUID. All clients fetch the same published JSON; `target_bindings` is a shared MAC-to-stable-target map, not a set of per-client answer files.

The Feclora PXE Server is the single deployment component containing DHCP,
Caddy and the services needed to distribute Live boot assets and publish
answer files. DHCP and Caddy are internal parts of this server, not external
dependencies. In authoritative/isolated DHCP mode, dnsmasq may still advertise the legacy
option 224 locator for compatibility, but generic ISO/USB Live ignores it.
ProxyDHCP may include the locator in its PXE-specific response. The iPXE
unattended handoff passes the job-specific answer URL directly to Live; this
is the only automatic answer-download path.

The PXE Server publishes the Live kernel, initramfs and squashfs and the
shared answer JSON through Caddy. It does not proxy storage access, mount remote
repositories or execute restoration. Admitted Live clients use the explicit
iPXE handoff to fetch and validate the answer. Generic ISO/USB boots skip
answer discovery and enter the normal interactive session.

No per-Client identity medium is required for PXE admission; the admission ledger records reported MAC addresses for operational selection and limits only. Encrypted image artifacts use the one-time symmetric age passphrase entered by the operator and delivered over the admitted Client's plain TCP control connection; it is not encrypted in transit. Neither the answer JSON nor the deliberately HTTP-only PXE transport contains a passphrase, recipient, or identity.

## Deployment preparation

The GTK PXE answer publication workflow accepts a prewritten JSON answer from a local file, HTTP/HTTPS URL, configured repository path or SCP source. For HTTP/HTTPS, the Server downloads the document directly, verifies TLS certificates, rejects redirects and embedded URL credentials, and enforces the 64 KiB limit. For SSHFS/SFTP, NFS and SMB/CIFS, the selected repository must already be mounted and identity-verified; the answer path is relative to its mount root. For S3, the path is an object key relative to the configured bucket prefix. SCP can also fetch directly from a configured SSHFS repository definition, reusing its protected SSH private key and known_hosts data with strict host-key verification; the SSHFS mount need not be active for this SCP mode. Repository credentials are never entered into the answer form.

All sources pass the same strict JSON schema validation before the Server
publishes the document through Caddy over HTTP under a generated job UUID. It
also publishes an iPXE admission wrapper and a separate job-specific boot
script. The boot script is available only through the admission endpoint, not
through Caddy's static file server.

The PXE Server does not host, copy, mount or proxy the image repository. It
serves the Live boot assets and the answer JSON only. The Live client is
responsible for connecting directly to external SSHFS, NFS, SMB/CIFS and S3
repositories using Feclora's normal client-side repository configuration and
protected credential handling. Do not send repository credentials in the
answer file. PXE job participation is associated with the reported MAC address.

## Answer document: shared DeploymentJob schema version 1

The answer is the same bounded, data-only `DeploymentJob` used by PXE and by an operator-selected local answer file. It includes the coordinator IPv4 address and control port so a USB-sourced answer can join the same Server without inferring the endpoint from an HTTP URL. These are connection coordinates, not credentials. It contains no shell commands, Python, arbitrary command-line arguments, local `/dev/...` paths, usernames, passwords, private keys, certificates or image passphrases. The retired standalone schema-v2 answer shape is unsupported.

```json
{
  "schema_version": 1,
  "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
  "operation": "restore",
  "image_id": "fedora-workstation",
  "target_type": "disk",
  "authorized_clients": ["52:54:00:12:34:56"],
  "network_interface": "auto",
  "transport": "unicast",
  "start_policy": "automatic",
  "expected_clients": null,
  "start_deadline": null,
  "repository_id": "nas-images",
  "coordinator_address": "192.0.2.10",
  "coordinator_port": 9555,
  "confirm_destructive": true,
  "target_bindings": {
    "52:54:00:12:34:56": {"wwn": "wwn-client-1", "serial": null}
  }
}
```

The target is selected by stable hardware identity (WWN and/or serial), never by a hard-coded device path. Each Live Client resolves exactly one matching local target and rechecks that identity immediately before writing. Missing or ambiguous matches fail closed.


## Security boundary

The answer can authorize a destructive operation, so it must not be treated as harmless configuration. It is published only through the privileged `publish_pxe_answer` backend action, is scoped to one generated job UUID, and can be revoked through `revoke_pxe_answer`. The GTK exposes publication and revocation as contextual PXE controls. A new PXE session clears stale published answer directories. Successful explicit DeploymentJob cancellation revokes its answer. Answers do not expire automatically and can be reused until revoked or cleared by a new PXE session. Clients validate the shared schema and repository integrity metadata before any write. The answer is deliberately served over HTTP without cryptographic authenticity or transport-confidentiality protection; an attacker able to modify HTTP traffic or the Server's published file can alter the instructions. The workflow does not cryptographically identify individual Clients; its admission ledger records reported MAC addresses for operational limits only. The one-time image passphrase is delivered separately through the admitted Client's plain TCP control connection and is not encrypted in transit. It is never embedded in the HTTP answer or sent over the deliberately HTTP-only PXE transport. Age protects image artifacts, not the answer JSON or the HTTP transport.

The PXE Server can register the MAC address supplied by iPXE on the first
unattended boot request. The backend accepts a maximum number of distinct MAC addresses, a serving-time deadline, or both; the current operator GTK navigation does not expose those PXE admission controls. Both fields
are empty by default: no client-count or time limit is imposed unless the
administrator explicitly enters one. Repeated requests from a MAC already
registered do not consume another client slot. When a configured client cap
is reached, new MAC addresses are refused; after a configured time deadline,
all admission and boot-script requests are refused. The ledger is root-owned
and persists for the lifetime of the PXE session. This is an operational
admission limit, not a security boundary: a Client can spoof a MAC address. The admission gate does
not stop an already-running restore, invalidate a boot script already
retrieved by a client, or revoke the JSON answer file itself. The JSON answer
URL remains a public job-scoped locator until explicit revocation or stale
session cleanup; the MAC limit is an operational admission control, not a
security boundary.

## Repository and client model

ISO and PXE Live clients run the same Feclora application and access
repositories directly, using the normal client-side repository manager and
its protected credential storage. The PXE Server is not a storage gateway.
Clients are selected operationally by the reported MAC address; no per-Client
credentials are part of this workflow. The answer file contains repository selection
and restore parameters only, never passwords, keys or credential-bearing URLs.
The unattended PXE adapter resolves the selected ID through the existing
client-side repository managers. SSHFS, NFS and SMB/CIFS use the normal managed
mount lifecycle and protected credentials; S3 uses the normal encrypted
credential store and object repository adapter. The PXE answer never contains
a URL, credential reference or secret.

PXE is only a boot transport. After Live starts, storage access and restoration are performed by the Client itself. The single schema-v1 shared `DeploymentJob` path runs through the persistent Client/Server runtime and uses its plain TCP control channel and durable deployment journal for job state and progress. The Client also retains its local operation records. There is no legacy schema-v2 answer executor or HTTP restore-report protocol.

## Provider support status

The answer selects an existing repository by ID. The Live client uses the
same RemoteRepositoryManager for SSHFS, NFS and SMB/CIFS, including its normal
mount verification, usage lease and protected credential handling. S3 uses
S3RepositoryManager, its usage lease, encrypted credential store and normal
image-set download path. The PXE Server never accesses these repositories.

## Current status and acceptance

- [x] Stage the same Fedora Live kernel, initramfs and squashfs for iPXE.
- [x] Provide interactive Live boot through iPXE.
- [x] Define and validate the bounded, data-only shared DeploymentJob answer contract.
- [x] Publish an iPXE MAC-admission wrapper and a separate job-specific boot
      script; serve the latter only after the Server has registered the MAC.
- [x] Add a Live boot-time HTTP answer downloader and schema validator; store the
      validated JSON in the root-only Live runtime directory.
- [x] Publish one shared schema-v1 DeploymentJob answer for every selected
      Client; each Client selects only its own target from the common
      `target_bindings` map. No per-Client answer files are generated.
- [x] Route schema-v1 PXE clients through the authenticated persistent Client
      runtime and create/start the matching Server job from the published
      answer. Automatic restore waits for every authorized Client to reach
      READY before the Server sends the image once.
- [x] Use the explicit job-scoped iPXE handoff for unattended PXE answer retrieval; generic ISO/USB boots ignore DHCP option 224.
- [x] Resolve the repository ID using the normal managed repository managers, unique WWN/serial target resolution,
      pre-write identity revalidation and existing whole-disk restore engine.
- [x] Expose contextual PXE service and answer publication/revocation controls without adding a fifth home-screen task.
- [x] Validate and atomically publish/revoke job-scoped JSON files through Caddy.
- [x] Register unique iPXE MAC addresses in a persistent Server-side admission ledger; enforce configurable distinct-client and/or elapsed-time limits, and deny direct static access to the boot script.
- [x] Clear stale answer files and handoff scripts when a new PXE session starts.
- [x] Keep answer files reusable; explicit revocation and stale-session cleanup remain available. Successful deployment-job cancellation revokes its published answer.
- [x] Connect the normal SSHFS, NFS, SMB/CIFS and S3 repository managers to the shared whole-disk restore engine.
- [x] Use the operation-scoped symmetric passphrase handoff for encrypted Client restores over the plain TCP control connection; keep the answer and PXE HTTP transport secret-free.
- [x] Apply age symmetric passphrase encryption/decryption across disk, partition, LVM, Stratis and Btrfs image paths. Recipient inventories and identity-file encryption are not supported.
- [x] Implement exact whole-disk target resolution, pre-write revalidation and
      execution through the existing verified whole-disk restore engine.
- [x] Run automated repository-manager and interrupted-operation tests for private credentials, provider failures and staging cleanup; live network-provider acceptance remains separate.
- [x] Use the operator-selected HTTP trust assumption; no cryptographic integrity mechanism is provided.
- [ ] Run the automated tests and add coverage for tampered answers, repository errors, ambiguous targets, target swaps and interrupted restore. BIOS/UEFI boot, Caddy on real networks and physical restore are mandatory maintainer-run release acceptance, separate from software completion gates.

PXE and ISO clients use the same persistent `DeploymentJob` execution model. Each Client reports READY, progress and terminal status through its plain TCP control connection; the Server records events in the deployment journal and the Client records its local result. No legacy schema-v2 answer adapter, HTTP restore-report path, age recipient inventory or locally provisioned age identity is retained. Automated Project validation and CodeQL gate software changes, but they do not establish physical PXE boot or restore behavior. BIOS/UEFI PXE boot, DHCP behavior, repository access and destructive restore on disposable targets remain mandatory maintainer-run release acceptance; record them in [MAINTAINER-ACCEPTANCE.md](MAINTAINER-ACCEPTANCE.md).
