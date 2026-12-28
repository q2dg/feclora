# Feclora

Feclora targets Fedora Linux 45 and its system Python 3.15. Python 3.12 and 3.14 are not supported CI targets.

Feclora is a Fedora-based Live appliance for disk and partition imaging,
local and remote cloning, recovery and network deployment. **GTK4/PyGObject/
libadwaita on Weston is the production operator interface on tty1.** The
independent root maintenance terminal remains on tty2.

The target graphical stack is native Wayland: Fedora's Weston package provides
the DRM/KMS compositor and kiosk-shell; Fedora's GTK4 and libadwaita packages
provide the operator interface. Feclora uses GDK's Wayland backend and does
not install Xorg, XWayland or Openbox. These components are installed directly
from the official Fedora 45 repositories; no custom RPM rebuild is part of the
project. GTK is enabled as the Live image operator interface; VM,
BIOS/UEFI and physical-hardware acceptance are tracked separately from
source-level validation.
See [build and validation](docs/BUILD.md) for the supported Fedora baseline and acceptance procedure.

## What it does

- Capture whole disks as QCOW2 or Partclone + manifest, and supported partitions as Partclone + manifest with automatic internal RAW fallback.
- Restore verified images to compatible disks or existing partitions, with
  explicit destructive confirmation.
- Clone local disks and partitions, or deploy images to multiple remote
  Clients through automatic transport negotiation, independent bounded TCP
  unicast streams, or one shared UDPcast multicast restore stream. Automatic
  transport probes every receiver and falls back to TCP before START if needed. Real multi-host
  throughput and disposable-media acceptance remain operator validation.
- Use local, WebDAV/WebDAVS, SSHFS, NFS, SMB/CIFS and S3-compatible image
  repositories. HTTP/HTTPS image origins are supported for restore and
  extraction; coordinated restore keeps origin access on the coordinator.
- Boot the same Live environment through PXE. Shared schema-v2 unattended
  restore supports whole disks and existing partitions for ordinary Live
  Clients; unattended PXE currently supports whole disks only and selects a
  compatible internal disk per Client. The coordinator automatically scans configured managed filesystem and S3
  repositories for one unique manifest-bound answer sidecar before enabling
  DHCP; ambiguous or missing candidates leave PXE interactive.
- Capture Btrfs subvolume streams with full or incremental `btrfs send`,
  optional gzip/xz/zstd/lz4 compression.
- Optional image encryption uses age symmetric passphrases only. Recipient
  inventories, identity files and compatibility with older recipient-encrypted
  images are intentionally unsupported. Disk, partition, LVM, Stratis and
  Btrfs image paths use the operation-scoped passphrase handoff. Proportional
  whole-disk restore does not yet support age-encrypted images; PXE answer JSON
  never carries passphrases, which are delivered separately through the
  plain-TCP Client/Server control channel when required. That channel has no
  TLS or peer authentication; use it only on an isolated, trusted network. See
  [image-encryption status](docs/IMAGE-ENCRYPTION.md). Artifact integrity
  metadata uses SHA-256.

The GTK language selector offers all 25 supported locales. Translation completeness and review status are tracked separately; see [gettext catalog status and workflow](po/README.md).

The Live session is ephemeral. Credentials and temporary
configuration are regenerated at boot; durable images belong in repositories
selected by the operator.

## Important scope limits

Filesystem and storage-layer support is conditional; consult the
[feature matrix](docs/FEATURE-MATRIX.md) before planning an operation.
Btrfs partition images remain limited to supported single-device filesystems.
The separate Btrfs subvolume stream workflow supports full and incremental
send/receive, but requires a filesystem-backed repository and an already
mounted destination Btrfs filesystem. It does not provision filesystems or
reconcile multi-device block layouts.

LVM logical volumes, closed raw LUKS2 containers and Stratis XFS filesystems
have distinct source and target requirements. These workflows operate only on
existing, explicitly selected storage objects; consult the feature matrix for
the supported combinations.

## Documentation

Start with the [step-by-step operator guides](https://q2dg.github.io/feclora/GETTING-STARTED.html)
or browse the [complete guide index](https://q2dg.github.io/feclora/GUIDES.html).

For supported scope and limitations, see the [feature reference](docs/FEATURE-MATRIX.md).
Maintainers and contributors should use the [technical documentation index](docs/index.md),
[build and validation guide](docs/BUILD.md), and [feature traceability](docs/FEATURE-TRACEABILITY.md).

## Build and test

Follow [docs/BUILD.md](docs/BUILD.md) for host prerequisites, static validation,
automated tests and build instructions.

## Built on

Fedora, Python, GTK4, PyGObject, Partclone, LVM2, cryptsetup, NetworkManager ,
dnsmasq, iPXE, Caddy, age, zstd, LZ4, Lorax and QEMU/KVM.

## License

GNU General Public License v3.0 or later. See [LICENSE](LICENSE).
