# DeploymentJob schema v2

A `DeploymentJob` is the canonical declarative contract shared by the Server,
Clients, answer-file workflow and deployment journal. Schema v2 rejects
schema-v1 documents; operators must regenerate or explicitly review and
re-export old jobs rather than silently reinterpret them.

## ISO and manually selected Clients

Non-PXE jobs retain explicit cohort selection:

- `authorized_clients` is a list of unique unicast MAC addresses selected for
  the job. It is an operational selector, not cryptographic authentication.
- `target_bindings` may bind each selected Client to a stable WWN/serial
  identity (and PARTUUID for partition jobs). It is used for explicitly
  preselected non-PXE destinations.
- `start_policy` supports manual, expected-client and deadline policies.
- A Live ISO boot remains interactive. DHCP option 224 is not interpreted as
  an instruction to start a restore. An operator must explicitly select an
  answer file or create/join a job.

## PXE admission

PXE jobs use dynamic admission. Their document must contain:

- `boot_method: "pxe"`
- `admission_mode: "interactive"` or `"unattended"`
- `authorized_clients: []`
- no `target_bindings`
- `max_clients`, `max_duration_seconds`, or both. Values are bounded to
  1–4096 Clients and 1–604800 seconds.
- `network_interface: "auto"`, a managed `repository_id`, and explicit
  `confirm_destructive: true`.

Interactive mode uses `start_policy: "manual"`; unattended mode uses
`start_policy: "automatic"`. The PXE HTTP admission service starts inactive.
The DeploymentService opens the job-scoped admission window when the validated
job starts and closes it when either configured limit is reached. If both are
set, the first reached closes admission. Clients already present in the
admission ledger remain valid and may finish connecting; new MACs are rejected.
MACs are used only for operational identity, deduplication and reporting, not
as credentials or an allowlist.

Unattended PXE restore supports whole disks only. The shared answer carries
`source_size_bytes` and `logical_sector_size` from the selected image
manifest. Each Client inventories its own disks and accepts exactly one
compatible internal disk. A disk is not treated as internal merely because
`RM=0`: the current conservative classifier also checks hotplug and known
internal transport metadata. Zero or multiple candidates, unknown transport,
or missing stable WWN/serial identity fail closed. The selected identity is
rechecked immediately before the first write. There is no per-MAC destination
binding.

## Transport and trust boundary

PXE boot assets and answer files use HTTP. Deployment control and unicast
payloads use plain TCP; multicast image payloads use UDPcast. Feclora does not
use TLS, certificates or a private CA. The deployment VLAN must be isolated
and trusted: HTTP and TCP traffic is neither encrypted nor authenticated, and
reported MAC addresses can be spoofed.

The answer contains no image passphrase. Optional age passphrases are sent
separately over the same plain TCP control connection and are not encrypted
in transit.

## Validation

Unknown fields, duplicate JSON keys, invalid MAC addresses, incompatible
start policies, missing admission limits and unsupported schema versions are
rejected. The Server validates the answer and repository manifest before
publishing or starting the job. The Client validates the shared contract and
image integrity before writing. A successful schema validation is not a
substitute for isolated-network, hardware or destructive-operation acceptance.
