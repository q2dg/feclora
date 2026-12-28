# Image encryption

## Optional, operator-selected protection

Image encryption with `age` is optional. The operator decides whether to enable it for each capture operation.

- When encryption is disabled, Feclora stores the generated image artifacts without an `age` envelope. No passphrase or encryption setup is required.
- When encryption is enabled, Feclora encrypts the image payload artifacts with `age` using a symmetric passphrase before publishing the image set. The operation must fail rather than publish a partially encrypted image set.
- The choice is independent of the selected source and representation: whole disks use QCOW2 or Partclone + manifest with per-partition RAW fallback, plus complete RAW fallback when no usable partition layout/bundle plan exists; partitions use Partclone + manifest with RAW retry; LVM and Stratis use Partclone-based filesystem payloads; Btrfs uses `btrfs send` streams. No supported capture format may silently disable encryption.
- Compression, where supported, is applied before encryption. QCOW2's internal format is not a substitute for optional artifact encryption.
- The manifest remains readable catalog metadata. It must accurately identify which artifacts are encrypted and record the stored artifact size and SHA-256 digest. Encryption is exclusively age symmetric passphrase mode; identity files and recipient inventories are not supported.

The GUI must present encryption as an explicit opt-in. It must not require a phrase when encryption is off. When the operator selects encryption, collect a passphrase in a password field and use it only for that operation. No recipient-based or identity-based age mode is supported.

## Secret handling

- Never put a passphrase in argv, environment variables, logs, manifests, repository metadata, durable operation definitions, deployment answer JSON, profile files or shell command text.
- Transfer a passphrase only through the operation-scoped volatile handoff. The worker consumes it once and removes the handoff on success, failure or cancellation.
- Restore, verification, browsing and extraction must request the passphrase only when the selected artifact is encrypted. Unencrypted artifacts must remain usable without any encryption setup.
- For coordinated remote save/restore jobs, the control service delivers the one-time passphrase only over the admitted Client's plain TCP control connection, without transport encryption. The Client uses it for save encryption only when selected, and for restore only when the received image is encrypted. Never put it in a DeploymentJob, answer JSON, PXE HTTP response or deployment journal, and never send it over the HTTP-only PXE transport.
- Clear coordinator and Client references when the job ends or fails, and clear each Client's copy as soon as the age process has consumed it.

Age must receive a passphrase through its controlling terminal prompt. Do not send it through stdin, a pipe, command arguments or environment variables. Plaintext staging must remain private, be removed on all failure paths, and be exposed to the selected restore or inspection operation only after age authentication succeeds.

## Image integrity and manifest

The manifest records each artifact's stored byte length and SHA-256 digest. Verification checks the stored bytes before decryption, then validates the decoded/decompressed payload and expected image size/format where supported. The manifest's encryption marker describes the envelope of each artifact; it must not contain secrets.

A published image set must never mix encrypted and unencrypted payload artifacts when encryption was selected. If encryption fails for any artifact, discard the staged image set and do not publish its manifest.

## Implementation status

This document defines the operator-facing contract: age encryption is symmetric and passphrase-only. Whole-disk QCOW2, Partclone-bundle and complete RAW fallback captures, standalone Partclone/RAW partition captures, active LVM logical-volume captures, Stratis XFS captures and Btrfs send streams support the optional symmetric age envelope. Physical disk, partition, LVM, Stratis and Btrfs restore; image verification; browsing; and partition extraction use an explicitly supplied one-time passphrase through the operation-scoped volatile handoff. Proportional whole-disk restore does not yet support age-encrypted images. The shared unattended answer never contains an image passphrase; when a coordinated restore needs one, the passphrase is delivered separately to the admitted Client over the plain TCP control connection, without transport encryption. The PXE answer itself remains plain HTTP and secret-free. Passphrase-based browsing, image verification and partition extraction use the same operation-scoped one-time passphrase. Extracting a partition from an encrypted disk image encrypts the resulting partition image with that same passphrase. QCOW2 does not support separate compression. Unencrypted artifacts remain usable without a passphrase or key setup.

The current operator workflow is described in [the operator workflow reference](OPERATOR-WORKFLOW.md); supported combinations and limitations are summarized in [the feature reference](FEATURE-MATRIX.md).
