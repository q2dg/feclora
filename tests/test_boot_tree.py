import tempfile
import threading
import time
import unittest
from pathlib import Path

from feclora.network.boot_tree import (
    LiveBootAssetError,
    render_ipxe_script,
    render_unattended_answer_ipxe_script,
    stage_live_boot_assets,
)


class LiveBootTreeTests(unittest.TestCase):
    def test_renders_http_live_boot_script(self):
        script = render_ipxe_script("192.0.2.10", 8080)
        self.assertIn("dhcp\n", script)
        self.assertIn(
            "kernel http://192.0.2.10:8080/live/vmlinuz "
            "root=live:http://192.0.2.10:8080/live/squashfs.img ro rd.live.image",
            script,
        )
        self.assertIn("feclora.pxe_mode=interactive", script)
        self.assertIn("rd.neednet=1", script)
        self.assertIn("initrd http://192.0.2.10:8080/live/initrd.img", script)
        self.assertTrue(script.rstrip().endswith("boot"))
        self.assertNotIn("menu ", script)
        self.assertNotIn("unattended", script)
        self.assertNotIn("chain ", script)

    def test_unattended_handoff_passes_job_and_admitted_mac_to_live(self):
        job_id = "123e4567-e89b-12d3-a456-426614174000"
        answer_url = f"http://192.0.2.10:8080/answers/{job_id}/answer.json"
        script = render_unattended_answer_ipxe_script(
            "192.0.2.10", job_id, answer_url, 8080,
        )
        self.assertIn(f"feclora.pxe_job_id={job_id}", script)
        self.assertIn("feclora.pxe_client_mac=${net0/mac}", script)
        self.assertIn(f"feclora.pxe_answer_url={answer_url}", script)

    def test_stages_kernel_initramfs_squashfs_and_script_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / "media"
            (live / "images" / "pxeboot").mkdir(parents=True)
            (live / "LiveOS").mkdir()
            (live / "images" / "pxeboot" / "vmlinuz").write_bytes(b"kernel")
            (live / "images" / "pxeboot" / "initrd.img").write_bytes(b"initrd")
            (live / "LiveOS" / "squashfs.img").write_bytes(b"squashfs")
            target = root / "http"
            staged = stage_live_boot_assets(str(live), str(target), address="192.0.2.10")
            self.assertEqual(set(staged), {"vmlinuz", "initrd.img", "squashfs.img", "boot.ipxe"})
            self.assertEqual((target / "live" / "squashfs.img").read_bytes(), b"squashfs")
            self.assertEqual((target / "boot.ipxe").stat().st_mode & 0o777, 0o444)
            # Staging is idempotent for identical source payloads.
            stage_live_boot_assets(str(live), str(target), address="192.0.2.10")

    def test_boot_tree_lock_serializes_threads(self):
        from feclora.network.boot_tree import _boot_tree_lock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entered = threading.Event()
            release = threading.Event()
            second_entered = threading.Event()

            def first():
                with _boot_tree_lock(root):
                    entered.set()
                    self.assertTrue(release.wait(2))

            def second():
                self.assertTrue(entered.wait(2))
                with _boot_tree_lock(root):
                    second_entered.set()

            a = threading.Thread(target=first)
            b = threading.Thread(target=second)
            a.start()
            b.start()
            self.assertTrue(entered.wait(2))
            time.sleep(0.05)
            self.assertFalse(second_entered.is_set())
            release.set()
            a.join(2)
            b.join(2)
            self.assertFalse(a.is_alive())
            self.assertFalse(b.is_alive())
            self.assertTrue(second_entered.is_set())

    def test_stale_cleanup_waits_for_unattended_script_pair_publication(self):
        import os
        from unittest.mock import patch
        from feclora.network.boot_tree import (
            clear_stale_unattended_ipxe_script,
            publish_unattended_answer_ipxe_script,
        )

        job_id = "123e4567-e89b-12d3-a456-426614174000"
        answer_url = f"http://192.0.2.10:8080/answers/{job_id}/answer.json"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.chmod(0o755)
            first_script_published = threading.Event()
            allow_publication_to_continue = threading.Event()
            cleanup_finished = threading.Event()
            original_link = os.link
            publish_errors = []
            cleanup_errors = []

            def controlled_link(source, destination, *args, **kwargs):
                original_link(source, destination, *args, **kwargs)
                if Path(destination).name == "unattended-answer-boot.ipxe":
                    first_script_published.set()
                    if not allow_publication_to_continue.wait(2):
                        raise RuntimeError("test timed out waiting to continue publication")

            def publish():
                try:
                    publish_unattended_answer_ipxe_script(
                        str(root), "192.0.2.10", job_id, answer_url,
                    )
                except Exception as exc:
                    publish_errors.append(exc)

            def cleanup():
                try:
                    clear_stale_unattended_ipxe_script(str(root))
                except Exception as exc:
                    cleanup_errors.append(exc)
                finally:
                    cleanup_finished.set()

            with patch("feclora.network.boot_tree.os.link", side_effect=controlled_link):
                publisher = threading.Thread(target=publish)
                publisher.start()
                self.assertTrue(first_script_published.wait(2))
                cleaner = threading.Thread(target=cleanup)
                cleaner.start()
                time.sleep(0.05)
                self.assertFalse(cleanup_finished.is_set())
                allow_publication_to_continue.set()
                publisher.join(2)
                cleaner.join(2)

            self.assertFalse(publisher.is_alive())
            self.assertFalse(cleaner.is_alive())
            self.assertEqual(publish_errors, [])
            self.assertEqual(cleanup_errors, [])
            self.assertFalse((root / "unattended-answer-boot.ipxe").exists())
            self.assertFalse((root / "unattended-answer.ipxe").exists())

    def test_refuses_to_overwrite_different_existing_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / "media"
            (live / "images" / "pxeboot").mkdir(parents=True)
            (live / "LiveOS").mkdir()
            (live / "images" / "pxeboot" / "vmlinuz").write_bytes(b"kernel")
            (live / "images" / "pxeboot" / "initrd.img").write_bytes(b"initrd")
            (live / "LiveOS" / "squashfs.img").write_bytes(b"squashfs")
            target = root / "http"
            (target / "live").mkdir(parents=True)
            (target / "live" / "vmlinuz").write_bytes(b"old")
            with self.assertRaises(LiveBootAssetError):
                stage_live_boot_assets(str(live), str(target), address="192.0.2.10")


if __name__ == "__main__":
    unittest.main()
