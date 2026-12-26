# Image encryption

## Mandatory contract

Every Feclora image artifact is encrypted with **age symmetric passphrase mode**. There is no optional encryption toggle, no recipient-based mode, no public/private age identity, no recipient inventory and no key-distribution workflow.

The operator supplies the secret phrase for the operation. The same contract applies to every source and representation: whole disks, partitions, LVM logical volumes, Stratis filesystems, Btrfs streams, RAW, Partclone bundles, QCOW2/P2V output and any additional image format introduced later. Container-native encryption does not replace this artifact encryption.

Compression, when selected, is applied before age encryption. QCOW2 remains a valid virtual-disk container, but Feclora stores it inside the same age-encrypted artifact envelope as every other format; it is not an exception.

## Secret handling

- Never put the phrase in argv, environment variables, logs, manifests, repository metadata, durable operation definitions, deployment answer JSON, profile files or shell command text.
- The GUI collects the phrase as a password field and transfers it through the operation-scoped volatile handoff. The worker consumes it once and removes the handoff on success, failure or cancellation.
- Restore, verification, browsing and extraction must request the phrase through the same protected, operation-scoped mechanism before decrypting an artifact.
- For coordinated remote jobs, the operator enters the phrase once at the coordinator. The coordinator holds it only in volatile memory for that job and sends it to each admitted Client over that Client's authenticated TLS control session. Each Client acknowledges receipt before the coordinator may start destructive restore work. A Client that does not receive the phrase is not eligible to start. The phrase is never placed in the DeploymentJob, answer JSON, PXE HTTP response, or deployment journal, and is never sent over the deliberately HTTP-only PXE transport.
- Clear coordinator and Client references when the job ends or fails, and clear each Client's copy as soon as the age process has consumed it. Do not retain it in job state or operation history.

Age is invoked through its passphrase terminal prompt. The phrase must not be sent through stdin, a pipe, command arguments or environment variables. Plaintext staging remains private, is removed on all failure paths, and is only exposed to the selected restore/inspection operation after age authentication succeeds.

## Image integrity and manifest

The manifest records the encrypted artifact's stored byte length and SHA-256 digest. Verification checks the ciphertext bytes before age decryption, then validates the decoded/decompressed payload and expected image size/format where supported. Age authentication and the manifest digest are complementary checks.

The manifest must not contain the phrase or any recipient/identity metadata. The encryption marker identifies the age-encrypted artifact envelope; it does not select a recipient set.

## No legacy compatibility

Feclora is pre-release and has no image-encryption compatibility requirement. Recipient-encrypted artifacts, identity-file decryption, optional plaintext image artifacts, and old mixed encryption contracts are **unsupported**. Do not add fallback detection, migration, import compatibility or dual-mode APIs for them. An artifact that cannot be decrypted with the operation's symmetric phrase must fail closed.

The implementation is not yet compliant end to end. Recipient/identity code remains in capture, restore, verification, browsing, deployment and bootstrap paths; several image types do not yet accept the phrase, and the local/remote operation handoffs are incomplete. These are implementation defects to remove, not compatibility behavior to preserve. Track the work in [the operator workflow](OPERATOR-WORKFLOW.md) and [the audit findings](AUDIT-FINDINGS.md).
