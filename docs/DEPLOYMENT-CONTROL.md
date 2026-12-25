# Deployment control protocol

The Server/Client control plane uses TLS, the deployment coordinator and the
existing image-transfer and storage engines. TLS authenticates the Server to
each Client. Clients do not present certificates and the Server does not
authenticate individual Clients.

## Trust and job selection

The managed CA/Server certificate setup is described in
[Certificate management](CERTIFICATE-MANAGEMENT.md). Never place the CA
private key or Server private key in PXE/TFTP/HTTP boot assets.

## Framing and lifecycle

Control messages are length-prefixed JSON with a 16 KiB maximum frame, strict
message types, duplicate-key rejection and exact field-set validation.

For multi-Client restore, every selected Client completes the same
Server-authenticated TLS HELLO/JOB/READY exchange and independently approves
its local target. The Server arms the coordinated job only when the configured
readiness policy is satisfied. It then sends image data using the job's selected restore transport: unicast uses one independent TLS payload stream per Client with bounded concurrency; multicast sends each verified artifact once using UDPcast. Each Client
validates the manifest and artifact digests before writing and verifies its
destination by read-back. A failed transfer is recorded for that Client and
does not cancel peer transfers.

## Remote disk clone

Remote clone reuses the same Server-authenticated TLS control session. The
Server is the source; the Client is the receiver. Both operators make local
device choices and confirmations. The receiver is associated with its reported MAC address for job selection
and status tracking. The receiver revalidates its block device, streams
bounded chunks, checks SHA-256 and reads back the written range before
reporting success. See [Remote disk clone](REMOTE-DISK-CLONE.md).

## Persistent service and recovery

The persistent Server service uses the existing coordinator, control listener,
storage engines, local root-only IPC and hash-chained job journal. It is not
enabled at boot and runs one job per Server. It never resumes a TLS session or
storage operation after a process crash.

A clean unarmed stop can be restarted only when no Client session was
recorded. An interrupted job requires manual inspection of every affected
device and explicit operator reconciliation. Reconciliation records an
operator assertion; it does not roll back, resume or verify storage writes.
Automated tests do not establish real-network or destructive-storage
acceptance.

## Status and acceptance

This document is the protocol reference; it is not a feature-status checklist.
Current implementation and automated-test status are maintained in the
[feature matrix](FEATURE-MATRIX.md). Hands-on release acceptance is tracked in
the [maintainer checklist](MAINTAINER-ACCEPTANCE.md).
