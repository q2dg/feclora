# Image encryption

## Required operator contract

The intended operator-facing contract is **age symmetric encryption with a one-time passphrase only**. Feclora must not require recipient inventories, private age identity files, or key-distribution workflows. A passphrase must be delivered through a short-lived, operation-scoped channel and must never be stored in an image manifest, deployment answer, durable operation definition, command line or environment variable.

## Current implementation gap

The current source tree does **not** yet satisfy that contract end to end:

| Workflow | Current implementation |
|---|---|
| Whole-disk RAW/bundle capture | GTK offers one-time passphrase encryption, but also still exposes a separate recipient-based age option. |
| Partition, logical-volume, Stratis and Btrfs capture | The exposed age option uses configured recipients; these paths do not use the one-time passphrase flow. |
| Local whole-disk restore | The low-level `disk_restore.py` engine accepts a passphrase, but the normal API/local-operation restore path does not accept or deliver it; that path still supplies an age identity file. |
| Partition/LV/Stratis/Btrfs restore and proportional restore | Restore paths use age identity files; passphrase handling is not wired end to end. |
| Shared schema-v1 remote deployment and multicast restore | Client runtime and deployment configuration use age identity files; they do not consume the one-time passphrase used by the legacy PXE adapter. |
| Legacy schema-v2 PXE whole-disk restore | A one-shot passphrase handoff exists in the backend, but its GTK controls are on the unreachable legacy Server/PXE page. |
| Image browsing, verification and file/partition extraction | Encrypted artifacts are handled through identity-based paths; passphrase entry is not integrated into the active Images workflow. |
| Unattended local restore profiles | The profile executor accepts an age identity file supplied outside the profile; it does not accept a passphrase. |

Consequently, a whole-disk image can be created with a passphrase through GTK but cannot currently be restored through the ordinary local restore workflow using that passphrase. Other capture/restore paths still expose or depend on recipients and identities. Do not describe the current implementation as passphrase-only or claim that every encrypted artifact can be restored by entering one passphrase.

The operator contract in `OPERATOR-WORKFLOW.md` is the intended design. The code and the older recipient/identity documentation have not yet converged. The migration must cover capture, local restore, remote unicast/multicast, PXE, image verification, browsing, extraction and unattended profiles before recipient/identity support can be removed safely.

## Current format limits

The manifest-backed QCOW2 image path requires an uncompressed, unencrypted QCOW2 container. Legacy `.p2v.json` sidecar images, if encountered, are inventory-only compatibility entries and are not created by current capture workflows. QCOW2 is therefore not age-encrypted. Do not imply that a QCOW2 image is encrypted merely because the repository or transport is protected.

## Integrity and storage

For each manifest-backed artifact, Feclora records the encoded artifact size and SHA-256 digest. Verification checks the stored bytes before decoding and, where supported, validates the decompressed image size and format. Age authentication is an additional check for encrypted artifacts; it does not replace the manifest digest.

Private secrets must remain outside manifests, answer files, job records and repository metadata. Any eventual passphrase handoff must remain one-shot, scoped to the operation, held only in protected runtime storage, and cleared on completion, failure or cancellation.

## Compatibility

Existing recipient-encrypted images may still be encountered in configured repositories. The current compatibility paths rely on locally provisioned age identities. They are legacy behavior, not the intended operator contract; removing them requires an explicit migration or a decision to make those old images unsupported. Do not silently reinterpret recipient-encrypted artifacts as passphrase-encrypted.
