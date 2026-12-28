---
layout: default
title: Remote image repositories
---

<link rel="stylesheet" href="{{ '/assets/css/site.css' | relative_url }}">
{% include brand-header.html %}

![Illustrative repository configuration workflow]({{ '/assets/mockups/repository-setup.svg' | relative_url }})

*Illustrative mockup — not a screenshot. Provider choices and settings are conceptual.*


# Remote image repositories

Feclora stores image artifacts and manifests in an explicitly selected
repository. Remote storage services are provisioned, operated and backed up by
their administrators; Feclora implements only the client-side connection,
credentials, transfer, integrity and failure handling.

## Persistence on the Live appliance

Remote image data and the local connection configuration have different
lifetimes. The Feclora Live root is ephemeral, so the filesystem/S3 repository
registries under `/etc/feclora` and encrypted credential blobs under
`/etc/credstore.encrypted/feclora` are session state and are lost on reboot.
Re-create or provision those repository definitions and credentials in each
new Live session. The encrypted credential files are host-bound; copying the
blobs alone is not a credential backup or a supported migration procedure.

The remote repository's image objects remain under the remote provider's
retention and backup policy and are not deleted by rebooting Feclora Live.
Keep repository definitions and credentials in the organization's approved
secret/configuration management system if they must be provisioned again.
Do not store access keys in the Live image or ordinary documentation.

## Supported filesystem repositories

SSHFS, NFS, SMB/CIFS, WebDAV and WebDAVS are implemented in the root-managed filesystem repository model and mount manager. WebDAV uses `davfs2`; HTTPS uses the system TLS trust configuration. WebDAV credentials are supplied through systemd encrypted credentials and exposed to `mount.davfs` only as a private runtime secrets-file path. The imported source file must use davfs2 secrets syntax (`URL username password`) for the configured server/path; Feclora encrypts the file as a whole. Local USB/disk repositories use the local repository manager: the GTK Create image and Images views can explicitly mount a supported UUID-identified partition under `/run/feclora-local-repositories/` and later unmount it. Mounts are session-local and disappear on reboot; the current UI lifecycle is manual rather than automatically scoped to one operation.
Remote filesystem repository lifecycle is exposed through the privileged API and the Images page. The GTK WebDAV form provisions a host-bound encrypted `webdav` credential from a protected source file, registers WebDAV/WebDAVS definitions, and exposes mount, unmount and connectivity checks. Mounted WebDAV repositories participate in the existing local image repository selector for local capture, browsing, extraction and restore.

| Provider | Client mechanism | Authentication |
|---|---|---|
| SSHFS | `sshfs` | Dedicated SSH key and pinned host keys |
| NFS | `mount.nfs`, NFSv4.2 | Server export policy |
| SMB/CIFS | `mount.cifs`, SMB 3.1.1 | Protected credentials file |
| WebDAV | `mount.davfs` | Protected davfs secrets file via systemd credentials |
| WebDAVS | `mount.davfs` over HTTPS | Protected davfs secrets file; system TLS trust |

All managed mounts request `nosuid,nodev,noexec`. The manager verifies the
mounted source, filesystem type and access mode before returning a repository
to image operations. A verified mount identity is not a live connectivity or
read/write health check.

GTK image inventory holds a shared repository usage lease for the entire manifest scan. The lease prevents unmount, definition changes or removal from racing with the scan; it is released on both success and failure. S3 inventory similarly holds its object-repository usage lease while listing committed image sets. Inventory is a real remote read operation, not a connectivity probe, and may still fail or block according to the remote provider's behavior. Directory enumeration, manifest metadata and manifest-read I/O errors fail the inventory request rather than being presented as a successful partial or empty inventory; invalid manifest content and non-root-owned/non-regular manifest files remain excluded.

The image engine publishes immutable artifacts and a manifest commit marker.
Local publication uses no-overwrite links and publishes the manifest last.
Remote provider acceptance must additionally cover disconnects, stale mounts,
permissions, partial writes, concurrent readers and cleanup. The supported
distribution model is one publisher per image and multiple concurrent readers.

## Image sources and deployment data transports

HTTP/HTTPS manifest URLs are available in the GTK local restore workflow, the remote deployment job form and the partition-extraction workflow. For a coordinated deployment, only the Server downloads the complete image set into a private temporary directory and verifies the manifest, artifact sizes and SHA-256 digests before sending data to Clients. Clients never fetch the origin URL. URL-based extraction writes the extracted partition image set into the separately selected writable destination repository. The PXE HTTP service publishes kernel/initramfs/Live assets and shared answer JSON only; it is not an image-payload proxy.

The deployment coordinator separates control traffic from image data:

- HTTP is used for PXE boot assets and answer-file delivery.
- The plain TCP control channel carries job state, client readiness,
  manifests and results.
- Unicast image payloads use the existing bounded per-client plain TCP streams.
- Multicast image payloads use one UDPcast stream shared by the READY receivers.
- The coordinator does not provide an HTTP image-payload relay.

The coordinator reads mounted SSHFS, NFS, SMB/CIFS, WebDAV or WebDAVS artifacts directly from
the repository. It verifies files incrementally in bounded 1 MiB chunks before
sending them; it does not load a complete image artifact into RAM. The UDPcast
sender reads the source file, while each receiver writes into a private
0600 staging file on local storage. The receiver verifies the complete size
and SHA-256 against the manifest before the shared restore engine can write to
the destination block device. This disk staging is intentional: it preserves
verify-before-destroy semantics without requiring image-sized RAM.

S3 restore currently downloads the committed image set into a private
temporary directory on the coordinator's local filesystem before the
deployment transfer starts. This consumes temporary disk space, not
image-sized RAM. Clients also need enough local staging space for the
largest received artifact set. The implementation checks available space
before receiving; it does not silently fall back to buffering the image in
memory.

Do not describe PXE's Caddy service as an image relay. HTTP(S) URL restore is
a coordinator-side source, while WebDAV(S) is a mounted filesystem provider;
neither implies HTTP unicast fan-out of image payloads.

## S3-compatible object repositories

S3 is an object-store integration, not a filesystem mount. The object adapter, separate root-managed repository registry, encrypted credentials, API and GTK configuration are implemented. Local capture, inventory, verified download, inspection, verification, extraction and restore use private temporary staging; the adapter uses
the S3 HTTPS API directly and will not require FUSE. The same provider
configuration is intended to work with AWS S3, Cloudflare R2, Garage and
other services implementing the required S3 API operations.

Each repository consists of an endpoint URL, region, bucket, optional key
prefix and a dedicated access-key pair. Access is scoped to the bucket/prefix;
credentials are stored using the host's encrypted credential mechanism and
are never returned to GTK.

The object layout groups every image under its own key prefix, matching the
visual structure used by filesystem repositories:

```text
<repository-prefix>/
  <image_id>/
    <image_id>.manifest.json
    <image_id>.answer.json       # optional PXE unattended sidecar
    <artifact filenames from the manifest>
```

The manifest and optional PXE sidecar are siblings of the image artifacts.
Each artifact is uploaded to a unique immutable object key.
- Uploads use bounded multipart transfer for large artifacts.
- Feclora verifies object size and SHA-256 before committing an image.
- Failed multipart uploads are aborted where supported.
- The manifest is uploaded last and is the visibility/commit marker for the
  complete image set; the optional PXE sidecar is published separately and
  binds to the exact manifest SHA-256.
- Inventory lists only valid committed manifests; orphaned staging objects
  are not treated as images.
- The per-image prefix is the canonical S3 layout. Repositories created with
  the earlier root-level manifest layout must move each manifest (and any PXE
  sidecar) into its `<image_id>/` prefix before Feclora can inventory or use
  those images; payload objects already use that prefix. No legacy-layout
  auto-detection is performed.
- Restore downloads and verifies every referenced artifact before writing to
  a block device. Destructive restore never resumes automatically after an
  interrupted transfer.

The object adapter must use conditional no-overwrite operations where the
provider supports them. Provider compatibility tests must verify the required
conditional-write and multipart semantics; an endpoint is not considered
supported merely because it accepts basic S3 uploads.

### Distributed deployment jobs

For restore, the Server alone acquires a repository usage lease or downloads the committed HTTP(S)/S3 image set into a private temporary directory, verifies every artifact, and only then makes it available to the deployment transfer engine. Unicast restore delivers each Client's payload over plain TCP. Multicast restore sends each artifact once through UDPcast after distributing the expected manifest over the plain TCP control channel.

For remote capture, each Client resolves and mounts its own local repository definition using the `repository_id` in the job. The same repository ID and suitable credentials must be provisioned on the capturing Client; the Server does not mount, read, receive or relay the image payload. Filesystem providers (including WebDAV/WebDAVS) are written directly from the Client. S3 capture is staged privately on the Client and uploaded directly through the S3 API. The control channel carries readiness, progress and the final result only. Remote save jobs require exactly one Client.

### Live endpoint acceptance

An opt-in integration test exercises conditional object creation, manifest
commit, inventory, download and SHA-256 verification against a real
S3-compatible endpoint. Configure these environment variables on a trusted
test host (never commit them):

- `FECLORA_S3_TEST_ENDPOINT` — HTTPS endpoint URL.
- `FECLORA_S3_TEST_REGION` — signing region (Garage commonly uses its configured region; R2 uses `auto`).
- `FECLORA_S3_TEST_BUCKET` — pre-created test bucket.
- `FECLORA_S3_TEST_ACCESS_KEY_ID` and `FECLORA_S3_TEST_SECRET_ACCESS_KEY` — scoped test credentials.
- `FECLORA_S3_TEST_PREFIX` — optional dedicated prefix for the probe.

Run `python3 -m unittest tests.test_s3_live_compatibility -v`. The test
creates a uniquely named test image below
`feclora-compatibility-tests/` and deletes its objects in a `finally` block.
The credential policy needs list, get, put and delete rights only within that
test bucket/prefix. Run the test independently against each intended provider;
a successful AWS test does not establish Garage or R2 compatibility.

### Self-hosted and managed endpoints

For a self-hosted endpoint, Garage is a lightweight S3-compatible server
suitable for small and medium deployments. It can be exposed through Caddy or
Nginx with HTTPS, so the public-facing setup remains similar to a simple
HTTPS file service while Feclora uses authenticated object operations.

Managed S3-compatible services such as Cloudflare R2 avoid operating the
storage server. In either case, the endpoint and bucket remain external to
Feclora.

## Credentials

Repository definitions contain credential references, never secret values.
Imported credential files must be root-owned, regular, private files with no
symlink or hard link. Encrypted credentials are host-bound and must be
reprovisioned when moving to another Server or recovering after loss of the
host credential key.

Older installations may still contain plaintext credential files under
`/etc/feclora/credentials` from the retired file-backed store. Current Feclora
versions do not read or migrate that directory. Re-import any still-needed
credentials through the protected credential workflow, verify that each
repository connects successfully, and only then remove the obsolete files
under the host's credential-retention policy. Removing a file does not
necessarily guarantee physical erasure on SSDs, copy-on-write filesystems or
storage with snapshots.

SSHFS requires a private key and pinned host keys; SMB requires a protected
credentials file; WebDAV/WebDAVS require a protected `webdav` secrets file;
NFS uses server-side export policy. S3 requires a dedicated
access key ID and secret access key with least-privilege bucket/prefix
permissions.

## Operational boundary

Feclora does not create buckets, configure remote permissions, manage TLS
certificates on remote hosts, or administer storage servers. The operator
must provision the endpoint, bucket/export/share, access policy, network
reachability and backups before adding the repository in GTK.
