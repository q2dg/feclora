# Deployment control protocol

Feclora's Server/Client deployment control plane uses plain TCP. It does not
use TLS, certificates, a private CA, or transport-level peer authentication.
The same plain TCP connection carries control frames and, for unicast jobs,
the image or clone stream. Multicast image payloads use UDPcast.

**Network requirement:** run deployment only on an isolated, trusted deployment
network (preferably a dedicated VLAN). Anyone able to reach or intercept that
network can observe or alter control traffic, spoof a reported MAC address, or
interfere with a deployment. Do not expose the control port to an untrusted or
shared network.

## Framing and lifecycle

Control messages are length-prefixed JSON with a 16 KiB maximum frame, strict
message types, duplicate-key rejection and exact field-set validation. These
checks constrain message structure; they do not authenticate the sender or
provide confidentiality.

Each Client reports its MAC address for operational identification, deduplication
and status tracking. A MAC address is not a credential and can be spoofed. The
Server arms the coordinated job only when its configured readiness policy is
satisfied. Automatic restore transport selects TCP for one Client, or for any
cohort where a Client lacks multicast capability. For multiple multicast-capable
Clients, the Server probes the live multicast path before START; UDPcast is used
only when every Client confirms reception. Any explicit probe failure keeps the
control sessions READY and selects bounded independent TCP streams instead.
Static unicast and multicast selections remain available. Each Client validates
the manifest and artifact digests before writing and verifies its destination
by read-back. A failed transfer is recorded for that Client and does not cancel
peer transfers.

Optional age image encryption remains an artifact-level feature. Its
operation-scoped passphrase is delivered over the same plain TCP control
connection; it is not protected in transit. Use it only on the isolated,
trusted deployment network. The passphrase is not stored in the answer JSON
or deployment journal.

## Remote disk clone

Remote clone reuses the same plain TCP control connection. The Server is the
source; the Client is the receiver. Both operators make local device choices
and confirmations. The receiver is associated with its reported MAC address
for operational selection and status tracking. The receiver revalidates its
block device, streams bounded chunks, checks SHA-256 and reads back the written
range before reporting success. See [Remote disk clone](REMOTE-DISK-CLONE.md).

## Persistent service and recovery

The persistent Server service uses the coordinator, plain TCP listener,
storage engines, local root-only IPC and hash-chained job journal. It is not
enabled at boot and runs one job per Server. It never resumes a TCP session or
storage operation after a process crash.

A clean unarmed stop can be restarted only when no Client session was recorded.
An interrupted job requires manual inspection of every affected device and
explicit operator reconciliation. Reconciliation records an operator assertion;
it does not roll back, resume or verify storage writes. Automated tests do not
establish real-network or destructive-storage acceptance.

## Status and acceptance

This document is the protocol reference; it is not a feature-status checklist.
Current implementation and automated-test status are maintained in the
[feature matrix](FEATURE-MATRIX.md). Hands-on release acceptance is tracked in
the [maintainer checklist](MAINTAINER-ACCEPTANCE.md).
