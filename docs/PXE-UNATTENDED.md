# PXE and unattended deployment

Feclora's PXE services are opt-in and are not enabled at boot. TFTP is used
only for the first iPXE loader. iPXE obtains the boot script, kernel, initramfs,
Live root filesystem and answer file over HTTP. The deployment control plane
uses plain TCP; image multicast uses UDPcast.

## Normal boot and active admission

The ordinary `boot.ipxe` entry boots the same interactive Fedora Live system
as the ISO. With no active deployment job, clients remain in normal Live mode.
The PXE admission daemon starts inactive and does not open a deployment window
just because PXE services have been enabled.

The unattended answer wrapper sends the iPXE MAC to `/pxe/admit/<mac>`.
When a matching unattended job is active, the Server records the MAC in its
admission ledger and returns the job-scoped boot script. If no job is active,
the endpoint chains to the normal interactive Live boot. The job-scoped
window opens when DeploymentService starts and is bounded by the configured
client count, elapsed time, or both. Whichever limit is reached first closes
admission. Previously admitted MACs remain valid for retries and delayed
connections; new MACs are rejected. The ledger is not an authentication
mechanism.

## Shared answer contract

An unattended PXE answer is one schema-v2 `DeploymentJob`:

- `boot_method` is `pxe` and `admission_mode` is `unattended`.
- `authorized_clients` is empty; there is no MAC allowlist.
- `target_bindings` is absent; no destination is preassigned by MAC.
- `max_clients` and/or `max_duration_seconds` define the admission window.
- `source_size_bytes` and `logical_sector_size` are copied from the verified
  image manifest by the Server before the job is published.
- The configured coordinator IPv4 address and TCP port are embedded in the
  shared answer, so clients do not infer them from the answer URL.

The same JSON is published once and used by every admitted Client. It is data,
not shell code. A generic ISO boot does not auto-discover it from DHCP; the
operator must explicitly select an answer file in the ISO/USB workflow.

## Automatic target selection

Unattended PXE restore selects a whole disk locally on each Client. The Client
compares disk geometry with the source image and uses conservative inventory
metadata: removable and hotplug devices are rejected, and an unknown transport
is not assumed to be internal. Exactly one compatible internal disk must
remain. Zero or multiple candidates, or absence of a stable WWN/serial identity,
causes a safe refusal. The selected device is revalidated immediately before
the first destructive write. There is no fallback to the first disk and no
per-client target map.

The Client receives the image through the configured unicast TCP or UDPcast
multicast path. Multicast receivers stage the complete artifact on local disk
and verify its size and SHA-256 digest before restore; the full image is not
loaded into RAM.

## Interactive PXE mode

Interactive PXE jobs use `admission_mode: "interactive"` and
`start_policy: "manual"`. They do not consume an unattended answer or start
a restore automatically. The operator must review and arm the job after the
required Clients are ready. The interactive PXE enrollment handoff to the
persistent Client control session is not yet complete; do not treat the
admission ledger alone as proof that a Client has joined the control session.

## Network security

There is deliberately no TLS, CA, certificate bootstrap or transport
authentication. The answer and PXE boot assets are served over HTTP, and
deployment control/unicast use plain TCP. Use a dedicated, isolated deployment
VLAN containing only intended equipment. A device able to reach or intercept
that network can read or alter traffic, and can spoof a reported MAC address.
Optional age image passphrases are delivered over plain TCP and are not
protected in transit. Do not expose these services to a shared or untrusted
network.

## Operational limits

- No active job: ordinary PXE Live boot, not unattended restore.
- Active unattended job: dynamic admission, shared answer, unique internal
  whole-disk selection and verify-before-write.
- Admission close: reject new Clients but preserve already admitted Clients.
- Admission count and timeout are admission-window limits, not a way to stop
  Clients already restoring.
- A Server restart never resumes an interrupted disk operation.
- ISO builds, BIOS/UEFI boots, real multi-host multicast and destructive
  hardware acceptance remain operator-owned validation.
