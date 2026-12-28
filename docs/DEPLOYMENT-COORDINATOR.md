# Deployment coordinator

The Server coordinates a shared `DeploymentJob` and tracks Client sessions by
reported MAC address. A MAC is an operational identifier for deduplication,
status and audit; it is not a credential and is not used as a pre-authorized
client allowlist for PXE.

For PXE jobs, the coordinator opens a job-scoped admission window. The
operator's configured client cap, timeout, or both close admission; if both
are configured, whichever is reached first wins. A closed window rejects new
Clients but does not invalidate Clients already recorded in the admission
ledger. Unattended mode starts after the window closes and at least one Client
is READY. Interactive mode remains subject to explicit operator ARM.

The Server validates each Client's control connection against the PXE
admission ledger before registration. The ledger and MAC address do not
provide cryptographic authentication. Deployment control and unicast data use
plain TCP; multicast payloads use UDPcast. Run only on an isolated, trusted
deployment network.

The coordinator does not resume a live session or storage operation after a
process crash. Operators must inspect affected devices and reconcile the
interrupted journal before creating another job.
