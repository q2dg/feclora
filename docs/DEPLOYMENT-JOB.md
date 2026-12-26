# Deployment job contract (schema version 1)

Server and Client modes share a validated JSON deployment-job document. The
job is a declarative description sent over a TLS control session in which the
Client verifies the Server certificate. It is not a credential, Client
identity, target-device path or authorization to write. The Server associates
each session with the MAC address reported by the Client and checks it against
the active job's selected MAC list. Each Client performs local
device checks, and the Server operator explicitly ARMs the complete READY set.

**Encryption contract:** the operator enters the mandatory age symmetric passphrase once at the coordinator for each image operation. The coordinator delivers it transiently to each admitted Client over that Client's Server-authenticated TLS control session and requires receipt acknowledgement before START. The phrase is not part of this job document, answer JSON, PXE HTTP response or deployment journal. PXE answer delivery remains deliberately HTTP-only and carries no secret. The current implementation is not yet compliant end to end; see [Image encryption](IMAGE-ENCRYPTION.md).

## Example: multi-Client restore with stable target bindings

~~~json
{
  "schema_version": 1,
  "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
  "operation": "restore",
  "image_id": "golden-image-2026",
  "target_type": "disk",
  "authorized_clients": ["52:54:00:12:34:56", "52:54:00:12:34:57"],
  "target_bindings": {
    "52:54:00:12:34:56": {
      "wwn": "0x5000cca123456789",
      "serial": "TARGET-001"
    },
    "52:54:00:12:34:57": {
      "wwn": null,
      "serial": "TARGET-002"
    }
  },
  "network_interface": "enp1s0",
  "transport": "unicast",
  "start_policy": "manual",
  "expected_clients": null,
  "start_deadline": null
}
~~~

## Field rules

- `schema_version`: exactly `1`.
- `job_id`: canonical UUID identifying one deployment attempt.
- `operation`: `save`, `restore` or `clone`. Clone is a direct physical
  Server-to-Client block stream. It supports unicast disk/partition fan-out
  without an intermediate image artifact.
- `image_id`: simple repository identifier for save/restore; clone jobs must
  set it to null.
- `target_type`: `disk`, `partition` or `logical_volume`. Logical-volume
  targets are supported for save and restore. Save supports whole disks and
  logical volumes; clone supports whole disks or partitions over unicast. A
  Client (interactive or persistent GTK mode) selects its own local destination device
  locally; the job never carries a Client device path.
  Raw LUKS2 container images use the same `partition` target type: unicast Clients dispatch them to the partition restore engine, which
  validates encrypted-container provenance and the included header UUID,
  writes raw ciphertext/header/keyslot bytes, verifies read-back and the
  resulting LUKS2 JSON metadata, and leaves the mapping closed. The Client
  must have `cryptsetup`; age-encrypted artifacts require the operation's secret phrase, delivered to the Client through a protected transient channel or entered locally. The phrase is never stored in the DeploymentJob control document. The persistent service
  and GTK API independently validate the selected LV against healthy local
  LVM topology before reporting READY.
- `authorized_clients`: non-empty allowlist of unique unicast MAC addresses.
  MAC is the operational identifier used to select and track each Client in the job.
- `target_bindings`: optional per-Client stable destination map keyed by
  selected Client MAC. For `start_policy: automatic`, it is mandatory and
  must bind every authorized Client. Whole-disk values contain `wwn` and
  `serial` (at least one required); partition values additionally contain
  `partuuid`, and require the parent disk WWN and/or serial. PARTUUID is the
  partition-table identifier, not the filesystem UUID. The Client resolves
  exactly one existing partition under exactly one matching parent disk,
  checks it before READY, and repeats the identity check immediately before
  writing. A missing/duplicate PARTUUID, mismatched parent, or changed target
  fails closed. These identifiers reduce accidental mis-targeting; they are
  not cryptographic device attestation and may be spoofable. The Remote Jobs
  visual Server form accepts one entry per Client as
  `MAC=WWN|SERIAL|PARTUUID` separated by semicolons; leave PARTUUID empty
  for whole-disk targets. On each Live Client, the Client page provides a
  local target-binding helper: select disk or partition, choose from the
  current local inventory, and generate the MAC/WWN/serial/PARTUUID binding.
  Copy that value into the Server form for the corresponding Client. The
  helper re-reads inventory through the privileged API when generating the
  binding, so a stale GUI selection fails closed. No /dev path is stored in
  the job. The Server cannot remotely browse Client storage inventories
  before a job session exists; bindings are therefore collected locally on
  each Client rather than inferred from the Server's own disks.
- `network_interface`: explicit Linux interface name for ISO/USB workflows;
  `auto` is reserved for PXE-booted Live clients that already have DHCP networking.
- `transport`: `unicast` or `multicast`. Multicast is restore-only and requires at least two authorized Clients. Its administratively scoped group (`239.0.0.0/8`) and even UDPcast portbase are generated by the form from the job UUID; operators do not enter either value. Unicast remains the default. UDPcast is not a client-authentication or encryption mechanism.
- `start_policy`: `manual`, `expected_clients`, `deadline` or `automatic`; the
  threshold/deadline policies require exactly one matching parameter.
  `automatic` is used for unattended disk or partition restore answer files
  with explicit destructive confirmation, a managed repository and a stable
  target binding for every authorized Client.
  Every authorized Client must reach READY before the Server automatically
  starts the job; no operator ARM action is expected.
- `post_action`: optional `none`, `reboot` or `poweroff` (default `none`);
  only valid for restore and clone. The Client requests the selected fixed
  `systemctl` action only after its own successful write/read-back verification
  and after sending its terminal result to the Server. A failed or interrupted
  Client never reboots or powers off.
- `source_device`: normalized Server-local /dev path, required only for
  direct clone jobs. It identifies the source, never a Client destination.
- `repository_id`: optional managed repository identifier for restore jobs;
  it is not a filesystem path.

Unknown fields and unsupported schema versions are rejected. Older schema-v1
jobs without optional fields remain readable.

## Safety boundary

The schema never contains a Client destination /dev path, shell command,
arbitrary executable, password or private key. A stable WWN/serial binding is
not a path and cannot be used to bypass local inventory or safety checks.
Without a binding, the established interactive Client target-selection path
remains in effect.

A logical-volume restore is preflighted against the Client local LVM inventory
and must target an existing active, unmounted linear or thin LV. The restore
engine re-collects inventory immediately before writing. It never creates,
resizes, activates or otherwise changes PV/VG/LV metadata. RAID, striped,
cache, snapshot and unknown layouts are rejected.

A parsed job does not authenticate a peer or start a write. Production control
traffic uses TLS with Server-certificate verification by the Client only. The Server associates each session with the MAC address reported by the
Client and checks it against the active job's selected MAC list.
The Client checks its own selected target and reports READY only after local
preflight and typed confirmation. The Server requires the complete authorized READY set and a separate explicit
ARM action for interactive jobs before it sends START. The narrowly scoped
`automatic` answer-file policy is the exception: it requires every authorized
Client READY and explicit destructive opt-in in the validated job, then starts
the existing authenticated control workflow without a manual ARM.

The shared answer-file workflow uses the same Server-authenticated TLS
control plane and persistent deployment runtime as interactive Remote jobs.
One schema-v1 JSON document is published once and consumed identically by every
Client; each Client selects its own stable target binding by its local MAC.
Disk targets bind WWN/serial; partition targets bind the parent disk identity
plus PARTUUID. The Client resolves only an existing partition and revalidates
both parent and partition immediately before writing. The answer is served
through Caddy over the existing HTTP service, without per-Client answer
variants or credentials. Both target types use the shared disk/partition
restore dispatcher and post-write verification.
Other repository providers, replay/expiry controls and GTK result reconciliation
remain software backlog; physical/network acceptance is optional. Do not infer authorization from PXE boot,
a DHCP lease, a URL or a job UUID.

## Managed remote image repository

A restore job may include the optional `repository_id` field. It is a simple
managed-repository identifier, never a filesystem path. Job creation resolves
it through the root-owned repository registry and requires the corresponding
mount to be active and verified before reading the image manifest. Persistent
Server startup resolves the same ID again and verifies the image trust policy
before accepting the job. The selected mount must remain available for the
lifetime of the restore.

The GTK Remote Jobs editor is organized as a three-stage wizard: (1) operation,
target type and image/source; (2) authorized Clients, stable per-Client
target bindings and start/network policy; (3) a review of the resolved job,
per-Client target identity or interactive local selection, destructive-write
warning and explicit confirmation. Moving between stages only changes the
visible form section; it does not create, publish or arm a job. The final
"Save definition" action still passes the assembled document through the
privileged API and the shared schema validator. The advanced JSON editor and
import workflow remain available for exact schema-level work. The Server does
not invent remote inventory: operators generate stable bindings on each Live
Client using its local inventory helper and paste them into stage 2.

GTK's remote restore workflow exposes mounted, verified repositories.
All restore jobs use the same selected repository and authenticated unicast transport. Save
and direct clone jobs do not accept `repository_id`; Client captures continue
to use the Server's configured repository.
