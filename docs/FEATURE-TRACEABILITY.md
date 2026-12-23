# Feature traceability

This file is the review index connecting user-visible capabilities to source,
automated checks and owner-run acceptance. It is intentionally separate from
the descriptive feature matrix: a feature is not considered verified merely
because an implementation description exists.

| ID | Capability | Source of implementation | Automated verification | Owner-run acceptance |
|---|---|---|---|---|
| F01 | GTK/Weston kiosk and VT ownership | `src/feclora/gui_gtk.py`, `src/feclora/data/feclora-gtk.service`, `kickstart/feclora-live.ks` | `tests/test_kiosk_boot.py`, `tests/test_gtk_frontend.py` | Visible BIOS/UEFI boot, physical keyboard, DRM recovery, tty2 handoff |
| F02 | GTK language catalog and RTL shell | `src/feclora/ui_catalog.py`, `src/feclora/gui_gtk.py`, `po/*.po` | `tests/test_ui_catalog.py`, `tests/test_gettext_catalogs.py`, `build/export_gettext_catalogs.py` | 15 UI locales (en, es, ca, gl, eu, fr, de, it, pt, pt_BR, zh_CN, pl, nl, sv, fi) have complete PO catalogs; 10 remain incomplete translation targets. Continue visual review of all enabled locales; RTL acceptance remains pending for Arabic. |
| F03 | Privileged API contract | `src/feclora/api.py`, `src/feclora/ui_api.py`, `src/feclora/gtk_api.py` | `tests/test_api.py`, `tests/test_gtk_api.py`, `tests/test_ui_api.py` | Fedora Live permissions, sudo allowlist and real device/service integration |
| F04 | Persistent Server deployment lifecycle | `src/feclora/deployment/service.py`, `src/feclora/deployment/coordinator.py`, `src/feclora/deployment/journal.py`, `src/feclora/deployment/client_service.py` | `tests/test_deployment_service.py`, `tests/test_deployment_coordinator.py`, `tests/test_deployment_journal.py`, `tests/test_client_service.py` | Multi-host deployment, network loss and restart/recovery behavior |
| F05 | Physical multicast clone | `src/feclora/deployment/service.py`, `src/feclora/deployment/control.py`, `src/feclora/deployment/client_service.py`, `src/feclora/deployment/multicast_runtime.py`, `src/feclora/network/physical_multicast.py`, `src/feclora/network/udpcast.py` | `tests/test_api.py`, `tests/test_deployment_service.py`, `tests/test_deployment_control.py`, `tests/test_client_service.py`, `tests/test_multicast_runtime.py`, `tests/test_physical_multicast.py`, `tests/test_udpcast.py` | Multiple isolated VMs, real IGMP/UDPcast, disposable physical disks and read-back |
| F06 | Fedora-native GTK/Wayland package integration | `kickstart/feclora-live.ks`, `build/validate-gtk-candidate.sh`, `src/feclora/data/feclora-gtk.service` | `tests/test_kiosk_boot.py`, `tests/test_validation_shell.py` | Fedora 45 package transaction, Weston/logind/DRM session and visible BIOS/UEFI boot acceptance |
| F07 | Live ISO assembly | `build/build-iso.sh`, `kickstart/feclora-live.ks` | `tests/test_kiosk_boot.py`, `tests/test_qemu_boot_smoke.py` | Build ISO and visible BIOS/UEFI boot |
| F08 | Documentation and internal links | `docs/FEATURE-MATRIX.md`, `build/check_docs.py` | `tests/test_validation_shell.py` | Periodic external-link review; external sites are not a blocking CI dependency |
| F09 | Durable local disk-operation lifecycle | `src/feclora/storage/local_operations.py`, `src/feclora/storage/local_operation_service.py`, `src/feclora/gui_gtk.py`, `src/feclora/data/feclora-local-operation@.service`, `src/feclora/data/feclora-local-operation-recovery.service` | `tests/test_local_operations.py`, `tests/test_local_operation_service.py`, `tests/test_api.py`, `tests/test_gtk_frontend.py` | Live systemd worker, cancellation, reboot recovery and disposable-media acceptance |
| F10 | Read-only image browser and file extraction | `src/feclora/storage/image_browser.py`, `src/feclora/storage/image_manifest.py` | `tests/test_image_browser.py`, `tests/test_image_manifest.py` | Real RAW/QCOW2 images, Fedora appliance availability, read-only mount and cleanup acceptance |
| F11 | Remote repository identity and mount lifecycle | `src/feclora/storage/repository_manager.py`, `src/feclora/storage/repository_mount_service.py` | `tests/test_repository_manager.py`, `tests/test_repository_mount_service.py`, `tests/test_remote_repository_operation_lease.py` | Live SSHFS/NFS/SMB servers, outage behavior, NFS root-squash and concurrent operator acceptance |
| F12 | S3 object repository publication and retrieval | `src/feclora/storage/s3_repository.py`, `src/feclora/storage/s3_repository_manager.py` | `tests/test_s3_repository.py`, `tests/test_s3_repository_manager.py` | Optional live Garage/R2/AWS credentials, provider policy and failure-recovery acceptance |
| F13 | GTK history and system-page localization | `src/feclora/ui_catalog.py`, `src/feclora/gui_gtk.py` | `tests/test_gtk_frontend.py`, `tests/test_ui_catalog.py` | Visual review in all 15 enabled locales; remaining operational screens and RTL acceptance |

| F14 | GTK server, PXE and age-recipient administration localization | `src/feclora/ui_catalog.py`, `src/feclora/gui_gtk.py` | `tests/test_gtk_frontend.py`, `tests/test_ui_catalog.py` | Review all PXE/server workflows in the 15 currently shipped UI locales; execute DHCP/PXE only on an isolated test network |
| F15 | GTK stale asynchronous callback protection | `src/feclora/gui_gtk.py` | `tests/test_gtk_frontend.py`, `tests/test_gtk_api.py` | Interactive review under rapid page switching, API delay and cancellation on the appliance |

## Status vocabulary

Use these terms consistently in this index and the feature matrix:

- **Implemented** — the relevant code exists.
- **Integrated** — the normal GTK/API workflow reaches the implementation.
- **Automated** — the named automated tests pass on the exact commit.
- **Owner-accepted** — the owner has run the listed real-world procedure and
  recorded evidence against the exact commit.

These are independent states. A feature can be implemented and integrated
without being automated or owner-accepted. A test file existing is not a
passing test result. Owner acceptance must never be inferred from CI.

## Maintenance rule

When a feature's source or tests move, update this index in the same commit.
The validation script checks that every referenced source and test path exists.
