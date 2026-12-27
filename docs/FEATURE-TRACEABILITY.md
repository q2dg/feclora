# Feature traceability

This file is the review index connecting user-visible capabilities to source,
automated checks and owner-run acceptance. It is intentionally separate from
the descriptive feature matrix: a feature is not considered verified merely
because an implementation description exists.

**Live persistence boundary:** “durable” or “persistent” service state survives process/service restarts while the filesystem remains available; it does not imply reboot persistence on the default Live image. The default Live root overlay, including `/var/lib/feclora`, is lost on reboot unless an environment explicitly preserves it. No interrupted destructive operation is automatically replayed or resumed.

| ID | Capability | Source of implementation | Automated verification | Owner-run acceptance |
|---|---|---|---|---|
| F01 | GTK/Weston kiosk and VT ownership | `feclora/gui_gtk.py`, `feclora/data/feclora-gtk.service`, `build/kickstarts/feclora-live.ks` | `tests/test_kiosk_boot.py`, `tests/test_gtk_frontend.py` | Visible BIOS/UEFI boot, physical keyboard, DRM recovery, tty2 handoff |
| F02 | GTK language catalog and RTL shell | `feclora/ui_catalog.py`, `feclora/gui_gtk.py`, `po/*.po` | `tests/test_ui_catalog.py`, `tests/test_gettext_catalogs.py`, `build/export_gettext_catalogs.py` | All 25 UI locales are selectable and all 25 PO catalogs have complete non-empty entries. Ten machine-generated catalogs still need native-speaker linguistic review; the locale IDs should be recorded as part of that review. Visual review of enabled locales and Arabic RTL acceptance remain pending. |
| F03 | Privileged API contract | `feclora/api.py`, `feclora/ui_api.py`, `feclora/gtk_api.py` | `tests/test_api.py`, `tests/test_gtk_api.py`, `tests/test_ui_api.py` | Fedora Live permissions, sudo allowlist and real device/service integration |
| F04 | Process-independent Server deployment lifecycle (Live-session scoped) | `feclora/deployment/service.py`, `feclora/deployment/coordinator.py`, `feclora/deployment/journal.py`, `feclora/deployment/client_service.py` | `tests/test_deployment_service.py`, `tests/test_deployment_coordinator.py`, `tests/test_deployment_journal.py`, `tests/test_client_service.py` | Multi-host deployment, network loss, service restart/reconciliation, and confirmation that default Live journal state is lost on reboot and active I/O is never resumed |
| F05 | Remote unicast clone and unicast/multicast restore | `feclora/deployment/service.py`, `feclora/deployment/control.py`, `feclora/deployment/client_service.py`, `feclora/deployment/multicast_runtime.py`, `feclora/network/udpcast.py` | `tests/test_api.py`, `tests/test_deployment_service.py`, `tests/test_deployment_control.py`, `tests/test_client_service.py`, `tests/test_unicast_restore_fanout.py`, `tests/test_multicast_runtime.py`, `tests/test_udpcast.py` | Multiple isolated VMs, bounded unicast fan-out, UDPcast multicast and disposable physical disks/read-back |
| F06 | Fedora-native GTK/Wayland package integration | `build/kickstarts/feclora-live.ks`, `build/validate-gtk-candidate.sh`, `feclora/data/feclora-gtk.service` | `tests/test_kiosk_boot.py`, `tests/test_validation_shell.py` | Fedora 45 package transaction, Weston/logind/DRM session and visible BIOS/UEFI boot acceptance |
| F07 | Live ISO assembly | `build/build-iso.sh`, `build/kickstarts/feclora-live.ks` | `tests/test_kiosk_boot.py`, `tests/test_qemu_boot_smoke.py` | Build ISO and visible BIOS/UEFI boot |
| F08 | Documentation and internal links | `docs/FEATURE-MATRIX.md`, `build/check_docs.py` | `tests/test_docs_validator.py` | Periodic external-link review; external sites are not a blocking CI dependency |
| F09 | Process-independent local disk-operation lifecycle (Live-session scoped) | `feclora/storage/local_operations.py`, `feclora/storage/local_operation_service.py`, `feclora/gui_gtk.py`, `feclora/data/feclora-local-operation@.service`, `feclora/data/feclora-local-operation-recovery.service` | `tests/test_local_operations.py`, `tests/test_local_operation_service.py`, `tests/test_api.py`, `tests/test_gtk_frontend.py` | Live systemd worker, cancellation, service restart and disposable-media acceptance; verify reboot-loss behavior and manual inspection of interrupted targets |
| F10 | Read-only image browser and file extraction | `feclora/storage/image_browser.py`, `feclora/storage/image_manifest.py` | `tests/test_image_browser.py`, `tests/test_image_manifest.py` | Real RAW/QCOW2 images, Fedora appliance availability, read-only mount and cleanup acceptance |
| F11 | Remote repository identity and mount lifecycle | `feclora/storage/repository_manager.py`, `feclora/storage/repository_mount_service.py` | `tests/test_repository_manager.py`, `tests/test_repository_mount_service.py`, `tests/test_remote_repository_operation_lease.py` | Live SSHFS/NFS/SMB servers, outage behavior, NFS root-squash and concurrent operator acceptance |
| F12 | S3 object repository publication and retrieval | `feclora/storage/s3_repository.py`, `feclora/storage/s3_repository_manager.py` | `tests/test_s3_repository.py`, `tests/test_s3_repository_manager.py` | Optional live Garage/R2/AWS credentials, provider policy and failure-recovery acceptance |
| F13 | GTK history and system-page localization | `feclora/ui_catalog.py`, `feclora/gui_gtk.py` | `tests/test_gtk_frontend.py`, `tests/test_ui_catalog.py` | Visual review in all 25 enabled locales; remaining operational screens and RTL acceptance |
| F14 | GTK server and PXE administration localization | `feclora/ui_catalog.py`, `feclora/gui_gtk.py` | `tests/test_gtk_frontend.py`, `tests/test_ui_catalog.py` | Review all PXE/server workflows in the 25 shipped UI locales; execute DHCP/PXE only on an isolated test network |
| F15 | GTK stale asynchronous callback protection | `feclora/gui_gtk.py` | `tests/test_gtk_frontend.py`, `tests/test_gtk_api.py` | Interactive review under rapid page switching, API delay and cancellation on the appliance |
| F16 | Shared PXE/DeploymentJob schema contract and generated input invariants | `feclora/network/pxe_answer.py`, `feclora/deployment/job.py`, `feclora/storage/image_manifest.py`, `feclora/storage/partition_layout.py` | `tests/test_cross_component_contracts.py` | Verify schema compatibility against the built Live client and isolated PXE network; exercise generated disk-layout cases on disposable media only |
| F17 | Shared progressive GTK workflow navigation across local operations, remote deployment and image recovery | `feclora/workflow_wizard.py`, `feclora/gui_gtk.py` | `tests/test_workflow_wizard.py`, `tests/test_gtk_frontend.py` | Interactive review of Back/Continue, conditional stages, validation gates, asynchronous image browsing and remote Clone/Restore entry points in the Live compositor |
| F18 | Unattended local disk/partition restore profiles (backend/API) | `feclora/storage/restore_profile.py`, `feclora/storage/profile_executor.py`, `feclora/api.py` | `tests/test_restore_profile.py`, `tests/test_profile_executor.py` | GTK listing/creation/execution integration remains pending; owner-run acceptance must use disposable media and confirm target binding, expiry, single-use enforcement and read-back verification |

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
