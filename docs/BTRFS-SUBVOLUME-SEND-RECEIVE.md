# Btrfs subvolume send/receive

Feclora provides a dedicated `btrfs send`/`btrfs receive` engine and durable
local-operation actions for subvolume capture and receive. This workflow is
separate from Btrfs partition imaging: it stores a send stream, not a block
image of the filesystem.

## Capture

Capture accepts a subvolume directory, an image ID, a filesystem-backed image
repository and an optional read-only incremental parent. A writable source is
first snapshotted read-only in a temporary sibling directory. Nested
subvolumes are rejected because `btrfs send` would omit their contents.

The stream can be stored using one of these compression settings:

- `none`
- `gzip`
- `xz`
- `zstd`
- `lz4`

The required contract is age symmetric encryption with the operation's secret phrase. Compression, when selected, is applied first; the resulting stream is then encrypted. The current capture implementation still accepts a recipient file: that is a defect to remove, not a supported alternative. The GUI must collect the phrase and pass it through the operation-scoped volatile handoff.

The stream is written to private repository staging. Feclora records the
stored artifact's exact byte count and SHA-256 in the dedicated manifest, then
publishes the stream and manifest as one image set. The manifest records the
selected compression and whether age encryption was applied. The temporary
read-only snapshot is removed after the send attempt.

## Receive

Receive verifies the stored stream's size and SHA-256 before invoking Btrfs.
For an age-encrypted stream, Feclora must authenticate and decrypt it using the operation's secret phrase. It then decompresses the plaintext stream and passes the result to
`btrfs receive`.

Incremental receive requires the matching read-only received parent within the
selected destination filesystem. The destination Btrfs filesystem must already
exist and be mounted at the selected directory. Incoming data is received into
a hidden staging directory on that filesystem. The resulting subvolume's name
and received UUID must match the manifest before it is renamed into its final
location. A failed receive or failed provenance check is not reported as a
completed restore; partial receive data is retained in staging for inspection.

The current API still resolves configured recipient/identity files. This is inconsistent with the mandatory passphrase-only contract and must be removed. Receive must use the same operation-scoped phrase handoff as other image restores. No recipient-encrypted stream compatibility is required.

## Boundaries

- The repository must be filesystem-backed. S3 object-repository publication
  is not supported for Btrfs send streams.
- The destination filesystem must already be mounted; Feclora does not create
  filesystems or mount targets.
- It rejects nested subvolumes rather than attempting recursive orchestration.
- It is distinct from the existing single-device Btrfs partition-image path.

Automated regression tests cover gzip/xz/zstd/lz4 capture-and-receive round trips,
age encryption composed with gzip, corrupt-stream rejection for all four
compressed codecs, and age-authentication failure quarantine. The uncompressed
capture/receive path is covered as well. These tests run in CI; they do not imply
that every possible compression-and-encryption combination has been exercised.
