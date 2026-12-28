# Deployment coordinator

`feclora.deployment.coordinator.DeploymentCoordinator` is the in-process
state machine used by the persistent Server deployment service and its
plain TCP control protocol.

## Lifecycle

- Job: `created -> armed -> running -> completed|failed`; cancellation is
  terminal.
- Client: `connected -> ready -> running -> succeeded|failed`, or
  `connected|ready|running -> disconnected`.
- New clients cannot join after the job is armed.
- A client must be in the job's MAC allowlist and the caller must report that
  its control channel has already authenticated it.
- Manual start requires at least one ready client and an explicit `arm()`.
- Expected-client start requires the configured number of ready clients.
- Deadline start requires at least one ready client and the UTC deadline to
  have elapsed; the operator still explicitly calls `arm()`.
- Per-client results determine the final job result. A failed or disconnected
  client prevents the job from being reported as fully successful.

## Security and scope

The coordinator does not authenticate Clients. It associates each connected
session with the MAC address reported in the job handshake. The TCP connection is not authenticated or encrypted.
the Server to the Client; it does not establish the Client's identity.

The coordinator is thread-safe and keeps the active state in memory. When
configured with the deployment journal as its event sink, transitions are
persisted for operator review and restart reconciliation; live sessions and
active I/O are not resumed after a process restart. The coordinator itself
does not open sockets, start PXE/DHCP/TFTP, send network payloads, mount repositories
or invoke storage utilities. It does not trigger disk writes.
