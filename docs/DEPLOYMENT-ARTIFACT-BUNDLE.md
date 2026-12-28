# Deployment artifact bundle

## Goal

Define how independently produced deployment artifacts can be validated and
assembled into a coordinated deployment bundle. The answer generator and the
artifact consumers are deliberately separate tools:

1. A bootable Feclora Live ISO.
2. A selected or newly captured Feclora-restorable disk image and its manifest/artifacts.
3. One shared unattended answer file describing the deployment for the complete Client group.

The output is a versioned bundle with integrity metadata. The ISO, image and already-generated shared answer are selected as separate inputs and validated together. The bundle coordinator must not generate or modify the answer file.

## Keep the artifact roles distinct

- The Live ISO contains the generic Feclora runtime. It must not contain repository credentials, age identities, passphrases, private keys or per-machine target data.
- The image is a Feclora image set with a validated manifest and all referenced artifacts. Current whole-disk capture can publish either RAW or QCOW2 directly as a normal manifest-backed disk image; both formats use the regular repository and restore workflows. QCOW2 images use the standard manifest-backed image workflow. QCOW2/RAW sector capture does not repair guest boot dependencies or guarantee guest bootability.
- The answer is one schema-v2 `DeploymentJob` JSON document for every Client. It contains the managed repository/image references, operation and transport, For non-PXE cohorts it contains authorized MAC addresses and stable `target_bindings`; PXE answers have an empty MAC list, no target map, admission limits and verified image geometry. It contains no credentials, arbitrary commands or per-client answer copies.

## Target workflow

1. Build or select a Feclora Live ISO from pinned Fedora/Kickstart/application inputs. Record source revision, Fedora release, architecture, build-tool versions and ISO SHA-256.
2. Select an existing compatible Feclora disk or partition image. Whole-disk capture supports QCOW2 or Partclone + manifest; partition capture uses Partclone + manifest with internal RAW fallback only for unsupported filesystems. The answer target type must match the manifest image type. QCOW2 conversion preserves disk sectors but does not repair guest boot dependencies or prove VM bootability.
3. Independently generate the single shared schema-v2 answer with `build/generate-shared-answer.py` (or prepare it in the Remote Jobs editor). For non-PXE cohorts supply the image/repository IDs and one `MAC=WWN|SERIAL|PARTUUID` binding per Client. For PXE supply admission limits and verified source geometry; no MAC list or target map is generated. Transport is automatic by default in the Remote Jobs form (the CLI remains unicast by default); restore jobs may also force unicast or multicast. Automatic allocates the multicast group/port and probes every receiver before START, falling back to TCP if any receiver fails. The CLI generator accepts `--transport auto`, `unicast` or `multicast` for the same unattended mode. The generator validates the `DeploymentJob`, writes mode 0600 and never overwrites an existing answer.
4. Select the intended consumer workflow: local deployment, client/server unicast or multicast restore, or PXE boot. These are consumers of the same answer contract; PXE changes only the Live boot/answer-delivery path. All Clients consume the exact same JSON. Non-PXE clients resolve their explicit target binding; unattended PXE clients select exactly one compatible internal whole disk locally.
5. When a bundle is required, pass the already-generated answer file, ISO and image to `build/create-deployment-bundle.py` or the GTK bundle operation. The coordinator revalidates schema, cross-references, sizes and SHA-256 values; it does not generate, rewrite or split the answer.
6. Stage the bundle in a private temporary directory and publish atomically only after all checks succeed. Never overwrite an existing bundle. Emit a manifest/checksum file identifying the ISO, image artifacts and one shared answer.

## Boot and transport behavior

The same Live ISO supports USB/ISO boot and optional PXE boot. PXE supplies
the Live boot path and, where configured, the shared answer locator. For
coordinated restore, the coordinator alone accesses the configured image
repository, verifies/stages the image and distributes it to Clients through
the negotiated TCP/UDPcast data plane. Clients do not access the restore
repository or receive its credentials. The PXE HTTP service is not an image
payload proxy. For remote image creation, the capturing Client writes directly
to its configured repository.

For unattended multi-client restore, every Client downloads and processes the exact same answer JSON. Non-PXE clients resolve their explicit target binding by MAC; unattended PXE clients select exactly one compatible internal whole disk locally. Each Client validates its destination and joins the same DeploymentJob over plain TCP. The Server negotiates automatic restore transport after readiness: one Client uses TCP; multiple Clients use one UDPcast stream only after all receivers pass the live probe, otherwise bounded independent TCP streams are used. Explicit unicast and multicast selections remain supported. Do not generate per-client answer files or add PXE-specific certificate or credential infrastructure.

The bundle carries the shared answer as a separate JSON file. On USB/ISO Live, the operator explicitly selects that file through Restore → local partition/USB; Feclora mounts only the selected partition read-only for browsing. There is deliberately no automatic answer-file discovery at generic ISO boot. For PXE, the coordinator publishes the same answer over HTTP and the generated `boot.ipxe` admission flow delivers it to admitted unattended clients.

## Existing implementation versus remaining work

Already present in source:
- Fedora Live ISO build inputs and `build/build-iso.sh`.
- A build-host coordinator, `build/create-deployment-bundle.py`, that runs the Live ISO build, optionally captures an offline source disk or selects an existing image, validates a supplied shared automatic answer, and invokes the atomic bundle publisher. It is intentionally a consumer: it does not invoke the answer generator or alter the answer.
- `build/generate-shared-answer.py` generates and validates one canonical schema-v2 unattended job from explicit Client MAC-to-WWN/serial bindings for non-PXE jobs or dynamic PXE admission and source geometry. It is independent of the ISO build and can be used for USB/ISO or PXE boot.
- Feclora disk/partition image capture, manifest validation and repository publication.
- QCOW2 images use the canonical manifest-backed image pipeline.
- Shared schema-v2 unattended answer and ISO/USB/PXE Client runtime, including one-job multi-client unicast and multicast restore coordination.
- A separate recovery-ISO builder and Live boot service that embed an existing image and a target-bound, single-machine recovery answer under `/FECLORA/RECOVERY`, discover the mounted payload at boot and dispatch the guarded restore engine after revalidating target identity. This recovery answer is not the shared schema-v2 `DeploymentJob` used for unattended fleet restore and must not be substituted for it. The coordinated bundle workflow carries one shared answer unchanged for every Client. Per-MAC target bindings are present only for non-PXE cohorts; PXE uses dynamic admission and local unique-internal-disk selection.

Implemented bundle engine and durable GTK operation:
- `feclora/storage/deployment_bundle.py` assembles an already-built generic Live ISO, an existing Feclora whole-disk image set and one schema-v2 automatic `DeploymentJob` answer. It validates the El Torito boot catalog, manifest, every artifact size/SHA-256, image/job identity, repository reference, destructive confirmation, complete MAC-to-target bindings for non-PXE cohorts, or dynamic PXE admission with a unique internal-disk target policy.
- The builder canonicalizes the shared answer once, copies it byte-identically for every Client, emits a versioned `bundle-manifest.json` with file digests and optional source revision, stages privately, and publishes the completed directory with atomic no-replace rename. Existing output is never overwritten.
- A GTK imaging operation now accepts the base ISO path, selected mounted filesystem repository, disk image, bundle directory name and the exact shared schema-v2 DeploymentJob JSON. It persists the work through the existing durable local-operation worker. The shared answer can be generated in the existing Remote Jobs editor and copied into this operation with the “Use generated shared answer” control, or pasted manually; the repository/image/job references are checked again by the worker.
- Automated unit tests cover bundle assembly, cross-reference failures, corrupt artifacts, missing bindings, existing outputs and worker/API validation; execution/CI status must be checked separately.

Intentional tool boundary:
- The shared-answer generator remains an independent tool. The bundle coordinator and GTK bundle operation consume a previously generated or manually prepared answer. Do not merge these tools into a single wizard or command; keeping generation separate allows the same answer to be consumed by local deployment, unicast and PXE workflows.
- Automatic answer-file discovery from removable media is intentionally not implemented: the operator selects the file explicitly in Restore. The bundle builder remains a consumer of a previously generated answer and does not start a deployment or configure PXE publication.
- End-to-end integration/fault-injection coverage for interrupted staging, concurrent publication, stale repository/image references and multi-client unicast/multicast deployment.
- The imported native image is now eligible for this builder after its manifest and artifacts pass normal validation. VM boot repair and hypervisor acceptance remain separate.

## Acceptance criteria

- The answer generator independently creates one canonical shared answer. The build-host coordinator consumes that answer alongside the Fedora installer ISO and selected/captured Feclora disk image, then reports the published bundle and manifest digests.
- No partial bundle is visible after any failure; an existing bundle is never silently overwritten.
- The ISO is generic and contains no repository secrets or deployment-specific destructive target data.
- Exactly one answer file is generated and all Clients receive byte-identical JSON.
- Every authorized non-PXE Client has exactly one stable WWN/serial target binding; unattended PXE Clients resolve one compatible internal disk locally. No device path is embedded in the answer.
- Image type and manifest are compatible with the selected restore engine. Use manifest-backed Feclora QCOW2 images.
- The answer can be delivered through the existing trusted mechanism without new PXE authentication infrastructure.
- Unit/fault-injection tests cover all validation and publication failure paths. ISO creation, firmware boot, repository-provider behavior and real multi-host unicast/multicast remain separate maintainer-run acceptance tests.
