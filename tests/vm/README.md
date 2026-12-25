# PXE and Server/Client VM lab

This lab creates an isolated libvirt network with no libvirt DHCP service. Feclora Server must be the only DHCP/PXE authority on this test segment. Do not attach this network to a production bridge or a physical LAN.

The harness creates one Feclora Server VM and two PXE clients (legacy BIOS and UEFI). The Server VM starts from the Live ISO; both PXE clients are deliberately powered off after creation so they cannot attempt PXE before the Server is configured. PXE boot, unicast save/restore, and multi-client unicast/multicast restore acceptance remain operator-driven and must be recorded separately. The Server/Client control and data paths plus this multi-VM runbook are implemented, but the VM orchestrator does not drive them unattended.

## Host requirements

On a Fedora test host install qemu-kvm, libvirt, virt-install, virt-viewer, edk2-ovmf and qemu-img; start the libvirt daemon and verify that KVM/OVMF are usable. Fedora documents virt-install and PXE guest boot support: https://github.com/virt-manager/virt-manager/blob/main/man/virt-install.rst

## Run

~~~bash
sudo bash tests/vm/run-pxe-matrix.sh /path/to/feclora-live.iso
~~~

The script creates a private libvirt network named feclora-pxe-lab and three guests. Connect to their consoles with virt-viewer or virsh console. The client VMs remain powered off until explicitly started after Server setup. The host-side bridge is normally virbr-feclora with 192.0.2.1/24; configure the Server guest's test NIC as a static address such as 192.0.2.2/24. Do not configure a gateway or forward this test network.

In the Server guest:
1. Select the test NIC in Feclora Server mode.
2. Choose isolated DHCP and a small pool such as 192.0.2.100-192.0.2.150.
3. Type the exact authoritative-DHCP confirmation shown by Feclora.
4. Start PXE services; confirm dnsmasq, Caddy and firewalld are active.
5. Start the clients only after Server PXE services are active: `sudo virsh start feclora-pxe-bios` and `sudo virsh start feclora-pxe-uefi`. Confirm BIOS loads undionly.kpxe and UEFI loads ipxe-snponly-x86_64.efi, then iPXE fetches the Feclora kernel, initramfs and squashfs over HTTP. If a client is already running, shut it down and start it again after Server readiness.
6. Provision the root-owned Server/Client config files and test certificates described in docs/DEPLOYMENT-SETUP.md.
7. Create a whole-disk image, run one authenticated unicast restore to a disposable client disk, and verify the journal, destination read-back and result.

## Acceptance checklist

- [ ] Server Live ISO boots and discovers the isolated test NIC.
- [ ] ProxyDHCP mode does not allocate client addresses.
- [ ] Isolated DHCP mode serves only the isolated pool.
- [ ] BIOS iPXE chainloads and boots Feclora Live.
- [ ] UEFI iPXE chainloads and boots Feclora Live.
- [ ] HTTP boot assets are served from the selected Server interface only.
- [ ] Stop restores the original firewalld interface zone and stops transient units.
- [ ] Server-authenticated TLS control-plane test passes in CI.
- [ ] A disposable client target is selected and authorized locally before any write.
- [ ] End-to-end image transfer, restore, read-back and per-client result are verified.

Do not mark the TLS/artifact-transfer, disposable-disk restore or read-back items complete until those operations have actually run and the results have been recorded. VM PXE boot success alone does not prove a deployment or restore succeeded.

## Multi-client unicast and multicast restore acceptance

This acceptance is operator-driven and uses disposable targets only.

1. Boot the Server Live ISO and configure the repository and authenticated
   deployment service.
2. Boot both Client VMs through PXE or Live ISO and confirm that each can
   authenticate to the Server.
3. Create one restore job with both Client MACs and distinct stable target
   bindings. Each Client independently approves its local target.
4. Wait for the Server readiness barrier, then arm the job once.
5. Confirm that the Server opens one independent TLS unicast payload stream
   per READY Client. The Server bounds concurrent transfers. For multicast,
   verify the auto-allocated group/port and UDPcast receiver path instead.
6. Verify each Client's manifest/artifact checks, destination read-back and
   terminal result. Repeat with one receiver unavailable or deliberately
   failing and confirm the other Client's result remains independent.
7. Record Server/repository throughput, per-Client throughput, the job journal
   and final target identities.


## LUKS2 encrypted-partition restore acceptance

The dedicated loop-device test exercises the full raw encrypted-container path,
including the check that metadata-only verification cannot establish: the
restored container must unlock with the original key and expose the exact
plaintext bytes written before capture.

On a disposable Fedora/Linux test host, install `cryptsetup`, `util-linux`
(`losetup`, `sfdisk`, `lsblk`), `psmisc` (`fuser`), `coreutils`, and Python. From the repository
root run:

~~~bash
sudo bash tests/vm/run-luks2-partition-acceptance.sh
~~~

The script creates two sparse 160 MiB files in a private temporary directory,
partitions them, attaches them only as loop devices, formats the source
partition as LUKS2 with a temporary test key, writes a random plaintext payload
through the source mapping, and captures the raw encrypted partition. It then
runs the real unicast `execute_client_image_job` runtime with a locally
approved partition target and a job-bound transfer offer. A local stream
socket pair connects Feclora's actual framed control-message and
`send_image_set`/`receive_image_set` transfer protocol; the socket pair
stands in for an already-authenticated TLS stream and does not exercise TLS
certificate negotiation or network routing. The actual `restore_partition`
engine performs the destructive write, safety checks, raw read-back and
LUKS2 header verification against the second loop partition. The harness
confirms an incorrect key is rejected, opens the restored container using
the original key, and compares the decrypted payload byte-for-byte. Temporary
mappings, loop devices, key and files are removed by the exit trap. This
validates unicast Client-to-storage integration and framed artifact transfer,
not live network behavior or concurrent unicast transport.

This is an opt-in destructive test. It refuses to run without root and its
restore target is constrained to the exact loop partition created by the
script. Do not edit it to point at a physical disk, production volume, or
existing loop device. A successful run is evidence for this host/kernel/
cryptsetup combination only; record the OS, kernel, cryptsetup version and
commit SHA with the result. It does not replace hardware acceptance; this harness validates only the
unicast raw-container workflow.

## Cleanup

After recording results, remove the guests and isolated network:

~~~bash
for vm in feclora-pxe-uefi feclora-pxe-bios feclora-pxe-server; do
  sudo virsh destroy "$vm" 2>/dev/null || true
  sudo virsh undefine "$vm" --nvram --remove-all-storage 2>/dev/null || true
done
sudo virsh net-destroy feclora-pxe-lab
sudo virsh net-undefine feclora-pxe-lab
~~~