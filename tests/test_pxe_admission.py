import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from feclora.network.pxe_admission import PXEAdmission, PXEAdmissionError, _Handler


class PXEAdmissionTests(unittest.TestCase):
    def test_boot_url_prefix_rejects_out_of_range_ports(self):
        for port in (0, 65536):
            with self.subTest(port=port), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(PXEAdmissionError):
                    PXEAdmission(
                        str(Path(tmp) / "state.json"),
                        boot_url_prefix=f"http://192.0.2.1:{port}/pxe/boot/",
                        boot_script_path=str(Path(tmp) / "boot.ipxe"),
                        max_clients=None, max_duration_seconds=None,
                    )

    def test_admission_state_rejects_symlink_and_duplicate_json_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state.json"
            state.write_text('{"schema_version":2,"schema_version":2,"started_at":1,"macs":[],"active":false,"job_id":null,"admission_mode":"unattended"}', encoding="utf-8")
            state.chmod(0o600)
            admission = PXEAdmission.__new__(PXEAdmission)
            admission.state_path = state
            with self.assertRaisesRegex(PXEAdmissionError, "unreadable"):
                admission._read()
            state.unlink()
            target = root / "target.json"
            target.write_text('{"schema_version":2,"started_at":1,"macs":[],"active":false,"job_id":null,"admission_mode":"unattended"}', encoding="utf-8")
            state.symlink_to(target)
            with self.assertRaisesRegex(PXEAdmissionError, "unavailable or unsafe"):
                admission._read()

    def test_admission_lock_rejects_symlink_and_hard_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            admission = PXEAdmission(
                str(root / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(root / "boot.ipxe"),
                max_clients=None, max_duration_seconds=None,
            )
            admission.lock_path.unlink()
            target = root / "lock-target"
            target.write_text("", encoding="utf-8")
            admission.lock_path.symlink_to(target)
            with self.assertRaisesRegex(PXEAdmissionError, "lock is unavailable or unsafe"):
                admission._locked()
            admission.lock_path.unlink()
            target.write_text("", encoding="utf-8")
            admission.lock_path.write_text("", encoding="utf-8")
            target.unlink()
            __import__("os").link(admission.lock_path, target)
            with self.assertRaisesRegex(PXEAdmissionError, "lock file is unsafe"):
                admission._locked()

    def test_admission_state_rejects_non_finite_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state.json"
            state.write_text('{"schema_version":2,"started_at":NaN,"macs":[],"active":false,"job_id":null,"admission_mode":"unattended"}', encoding="utf-8")
            state.chmod(0o600)
            admission = PXEAdmission.__new__(PXEAdmission)
            admission.state_path = state
            with self.assertRaisesRegex(PXEAdmissionError, "unreadable"):
                admission._read()

    def test_boot_script_is_read_from_a_regular_non_symlink_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "boot.ipxe"
            script.write_bytes(b"#!ipxe\\necho boot\\n")
            admission = PXEAdmission(
                str(root / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(script),
                max_clients=None, max_duration_seconds=None,
            )
            self.assertEqual(admission.boot_script(), b"#!ipxe\\necho boot\\n")
            link = root / "boot-link.ipxe"
            link.symlink_to(script)
            admission.boot_script_path = link
            with self.assertRaisesRegex(PXEAdmissionError, "unavailable or unsafe"):
                admission.boot_script()

    def test_boot_script_rejects_oversized_and_writable_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "boot.ipxe"
            script.write_bytes(b"x" * 8193)
            admission = PXEAdmission(
                str(root / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(script),
                max_clients=None, max_duration_seconds=None,
            )
            with self.assertRaisesRegex(PXEAdmissionError, "unsafe"):
                admission.boot_script()
            script.write_text("echo boot\\n", encoding="utf-8")
            script.chmod(0o666)
            with self.assertRaisesRegex(PXEAdmissionError, "unsafe"):
                admission.boot_script()

    def test_unique_macs_consume_slots_once_and_retries_are_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "boot.ipxe").write_text("#!ipxe\\necho boot\\n", encoding="utf-8")
            admission = PXEAdmission(
                str(Path(tmp) / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/", boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=2, max_duration_seconds=None,
            )
            self.assertEqual(admission.admit("AA:BB:CC:DD:EE:01"), (True, "registered"))
            self.assertEqual(admission.admit("aa:bb:cc:dd:ee:01"), (True, "already registered"))
            self.assertEqual(admission.admit("aa:bb:cc:dd:ee:02"), (True, "registered"))
            self.assertEqual(admission.admit("aa:bb:cc:dd:ee:03"), (False, "PXE client limit has been reached"))
            self.assertEqual(admission.status()["clients_served"], 2)

    def test_time_limit_closes_admission_but_preserves_existing_clients(self):
        now = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            admission = PXEAdmission(
                str(Path(tmp) / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/", boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=None, max_duration_seconds=60, clock=lambda: now[0],
            )
            mac = "aa:bb:cc:dd:ee:01"
            self.assertTrue(admission.admit(mac)[0])
            self.assertTrue(admission.is_admitted(mac))
            now[0] = 1060.0
            self.assertEqual(admission.admit(mac), (True, "already registered"))
            self.assertFalse(admission.admit("aa:bb:cc:dd:ee:02")[0])
            self.assertFalse(admission.status()["accepting"])
            self.assertTrue(admission.is_admitted(mac))
            self.assertFalse(admission.is_admitted("aa:bb:cc:dd:ee:02"))

    def test_unlimited_admission_registers_macs_and_report_is_idempotent(self):
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            http_root = root / "http"
            job_id = "123e4567-e89b-12d3-a456-426614174000"
            answer = http_root / "answers" / job_id / "answer.json"
            answer.parent.mkdir(parents=True)
            answer.write_text('{"schema_version":2,"boot_method":"pxe","admission_mode":"unattended","authorized_clients":[]}', encoding="utf-8")
            report_path = root / "state" / "remote-reports.jsonl"
            admission = PXEAdmission(
                str(root / "state" / "admission.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(root / "boot.ipxe"),
                max_clients=None, max_duration_seconds=None,
                http_root=str(http_root), report_log_path=str(report_path),
            )
            mac = "aa:bb:cc:dd:ee:01"
            self.assertTrue(admission.admit(mac)[0])
            event = {
                "event_id": str(uuid.uuid4()),
                "operation_id": str(uuid.uuid4()),
                "operation": "restore_disk",
                "timestamp": "2026-11-15T12:00:00Z",
                "status": "started",
                "target": "/dev/sda",
                "image_id": "fedora-workstation",
            }
            self.assertTrue(admission.record_report(job_id, mac, event))
            self.assertFalse(admission.record_report(job_id, mac, event))
            # Revoking the answer prevents new boots but must not discard the
            # terminal status of a restore that already reported its start.
            answer.parent.chmod(0o700)
            answer.unlink()
            progress = {
                **event, "event_id": str(uuid.uuid4()), "status": "progress",
                "bytes_done": 100, "bytes_total": 100,
            }
            self.assertTrue(admission.record_report(job_id, mac, progress))
            rows = [__import__("json").loads(line) for line in report_path.read_text().splitlines()]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["client_mac"], mac)
            self.assertEqual(rows[0]["job_id"], job_id)
            self.assertEqual(rows[1]["status"], "progress")

    def test_started_report_rejects_invalid_published_answer_schema_and_method(self):
        import uuid

        for document in (
            {"schema_version": 2, "boot_method": "pxe", "admission_mode": "unattended", "authorized_clients": ["aa:bb:cc:dd:ee:01"]},
            {"schema_version": 1, "boot_method": "pxe", "admission_mode": "unattended", "authorized_clients": []},
            {"schema_version": 2, "boot_method": "iso", "admission_mode": "unattended", "authorized_clients": []},
            {"schema_version": 2, "boot_method": "pxe", "admission_mode": "interactive", "authorized_clients": []},
        ):
            with self.subTest(document=document), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                job_id = "123e4567-e89b-12d3-a456-426614174000"
                answer = root / "http" / "answers" / job_id / "answer.json"
                answer.parent.mkdir(parents=True)
                answer.write_text(__import__("json").dumps(document), encoding="utf-8")
                admission = PXEAdmission(
                    str(root / "state" / "admission.json"),
                    boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                    boot_script_path=str(root / "boot.ipxe"),
                    max_clients=None, max_duration_seconds=None,
                    http_root=str(root / "http"),
                    report_log_path=str(root / "state" / "remote-reports.jsonl"),
                )
                mac = "aa:bb:cc:dd:ee:01"
                admission.admit(mac)
                event = {
                    "event_id": str(uuid.uuid4()),
                    "operation_id": str(uuid.uuid4()),
                    "operation": "restore_disk",
                    "timestamp": "2026-11-15T12:00:00Z",
                    "status": "started",
                    "target": "/dev/sda",
                    "image_id": "fedora-workstation",
                }
                with self.assertRaisesRegex(PXEAdmissionError, "invalid dynamic-admission schema or boot method"):
                    admission.record_report(job_id, mac, event)

    def test_report_journal_enforces_monotonic_progress_and_terminal_state(self):
        import json
        import uuid

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            http_root = root / "http"
            job_id = "123e4567-e89b-12d3-a456-426614174000"
            answer = http_root / "answers" / job_id / "answer.json"
            answer.parent.mkdir(parents=True)
            answer.write_text('{"schema_version":2,"boot_method":"pxe","admission_mode":"unattended","authorized_clients":[]}', encoding="utf-8")
            admission = PXEAdmission(
                str(root / "state" / "admission.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(root / "boot.ipxe"),
                max_clients=None, max_duration_seconds=None,
                http_root=str(http_root),
                report_log_path=str(root / "state" / "remote-reports.jsonl"),
            )
            mac = "aa:bb:cc:dd:ee:01"
            self.assertTrue(admission.admit(mac)[0])
            operation_id = str(uuid.uuid4())

            def event(status, **fields):
                return {
                    "event_id": str(uuid.uuid4()),
                    "operation_id": operation_id,
                    "operation": "restore_disk",
                    "timestamp": "2026-11-15T12:00:00Z",
                    "status": status,
                    "target": "/dev/sda",
                    "image_id": "fedora-workstation",
                    **fields,
                }

            self.assertTrue(admission.record_report(job_id, mac, event("started")))
            self.assertTrue(admission.record_report(
                job_id, mac, event("progress", bytes_done=100, bytes_total=200),
            ))
            with self.assertRaisesRegex(PXEAdmissionError, "cannot move backwards"):
                admission.record_report(
                    job_id, mac, event("progress", bytes_done=90, bytes_total=200),
                )
            with self.assertRaisesRegex(PXEAdmissionError, "total cannot change"):
                admission.record_report(
                    job_id, mac, event("progress", bytes_done=110, bytes_total=300),
                )
            self.assertTrue(admission.record_report(job_id, mac, event("completed")))
            with self.assertRaisesRegex(Exception, "terminal report"):
                admission.record_report(
                    job_id, mac, event("progress", bytes_done=200, bytes_total=200),
                )
            rows = [json.loads(line) for line in
                    (root / "state" / "remote-reports.jsonl").read_text().splitlines()]
            self.assertEqual([row["status"] for row in rows],
                             ["started", "progress", "completed"])

    def test_partial_report_append_rolls_back_to_last_valid_event(self):
        import uuid
        from unittest.mock import patch
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            http_root = root / "http"
            job_id = "123e4567-e89b-12d3-a456-426614174000"
            answer = http_root / "answers" / job_id / "answer.json"
            answer.parent.mkdir(parents=True)
            answer.write_text('{"schema_version":2,"boot_method":"pxe","admission_mode":"unattended","authorized_clients":[]}', encoding="utf-8")
            report_path = root / "state" / "remote-reports.jsonl"
            admission = PXEAdmission(
                str(root / "state" / "admission.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(root / "boot.ipxe"),
                max_clients=None, max_duration_seconds=None,
                http_root=str(http_root), report_log_path=str(report_path),
            )
            mac = "aa:bb:cc:dd:ee:01"
            admission.admit(mac)
            operation_id = str(uuid.uuid4())

            def event(status, **fields):
                return {
                    "event_id": str(uuid.uuid4()), "operation_id": operation_id,
                    "operation": "restore_disk", "timestamp": "2026-11-15T12:00:00Z",
                    "status": status, "target": "/dev/sda",
                    "image_id": "fedora-workstation", **fields,
                }

            admission.record_report(job_id, mac, event("started"))
            original = report_path.read_bytes()
            real_write = os.write
            calls = 0

            def partial_then_fail(fd, data):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, data[:max(1, len(data) // 2)])
                raise OSError(28, "simulated PXE report disk full")

            with patch("feclora.network.pxe_admission.os.write", side_effect=partial_then_fail):
                with self.assertRaisesRegex(PXEAdmissionError, "simulated PXE report disk full"):
                    admission.record_report(job_id, mac, event("progress", bytes_done=10, bytes_total=20))

            self.assertEqual(report_path.read_bytes(), original)
            admission.record_report(job_id, mac, event("progress", bytes_done=10, bytes_total=20))
            self.assertEqual(len(report_path.read_text(encoding="utf-8").splitlines()), 2)

    def test_report_event_id_cannot_be_reused_for_different_payload(self):
        import uuid

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            http_root = root / "http"
            job_id = "123e4567-e89b-12d3-a456-426614174000"
            answer = http_root / "answers" / job_id / "answer.json"
            answer.parent.mkdir(parents=True)
            answer.write_text('{"schema_version":2,"boot_method":"pxe","admission_mode":"unattended","authorized_clients":[]}', encoding="utf-8")
            admission = PXEAdmission(
                str(root / "state" / "admission.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(root / "boot.ipxe"),
                max_clients=None, max_duration_seconds=None,
                http_root=str(http_root),
                report_log_path=str(root / "state" / "remote-reports.jsonl"),
            )
            mac = "aa:bb:cc:dd:ee:01"
            self.assertTrue(admission.admit(mac)[0])
            operation_id = str(uuid.uuid4())
            report = {
                "event_id": str(uuid.uuid4()),
                "operation_id": operation_id,
                "operation": "restore_disk",
                "timestamp": "2026-11-15T12:00:00Z",
                "status": "started",
                "target": "/dev/sda",
                "image_id": "fedora-workstation",
            }
            self.assertTrue(admission.record_report(job_id, mac, report))
            self.assertFalse(admission.record_report(job_id, mac, report))
            changed = {**report, "target": "/dev/sdb"}
            with self.assertRaisesRegex(Exception, "reused for a different report"):
                admission.record_report(job_id, mac, changed)

    def test_state_survives_admission_process_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "state.json")
            kwargs = dict(
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/", boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=1, max_duration_seconds=None,
            )
            (Path(tmp) / "boot.ipxe").write_text("#!ipxe\\necho boot\\n", encoding="utf-8")
            first = PXEAdmission(path, **kwargs)
            self.assertTrue(first.admit("aa:bb:cc:dd:ee:01")[0])
            second = PXEAdmission(path, **kwargs)
            self.assertFalse(second.admit("aa:bb:cc:dd:ee:02")[0])
            self.assertTrue(second.admit("aa:bb:cc:dd:ee:01")[0])

    def test_running_admission_daemon_uses_limits_from_active_deployment_job(self):
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "state.json")
            daemon = PXEAdmission(
                path,
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=20, max_duration_seconds=600,
                active=False, clock=lambda: 111,
            )
            job_owner = PXEAdmission(
                path,
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=1, max_duration_seconds=10,
                active=False, clock=lambda: 100,
            )
            job_owner.start_job(str(uuid.uuid4()), "unattended")
            self.assertEqual(daemon.status()["max_clients"], 1)
            self.assertEqual(daemon.status()["max_duration_seconds"], 10)
            self.assertFalse(daemon.admit("aa:bb:cc:dd:ee:01")[0])
            self.assertFalse(daemon.admit("aa:bb:cc:dd:ee:02")[0])

    def test_admission_is_inactive_until_deployment_job_starts_and_stops(self):
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            admission = PXEAdmission(
                str(root / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(root / "boot.ipxe"),
                max_clients=2, max_duration_seconds=60, active=False,
            )
            first = "aa:bb:cc:dd:ee:01"
            second = "aa:bb:cc:dd:ee:02"
            self.assertFalse(admission.admit(first)[0])
            self.assertFalse(admission.status()["active"])
            job_id = str(uuid.uuid4())
            admission.start_job(job_id, "unattended")
            self.assertTrue(admission.status()["active"])
            self.assertEqual(admission.status()["job_id"], job_id)
            self.assertTrue(admission.admit(first)[0])
            admission.stop_job(job_id)
            self.assertFalse(admission.status()["active"])
            self.assertTrue(admission.is_admitted(first))
            self.assertEqual(admission.admit(first), (True, "already registered"))
            self.assertFalse(admission.admit(second)[0])

    def test_admission_window_can_be_reopened_for_a_new_job_after_stop(self):
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            admission = PXEAdmission(
                str(Path(tmp) / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=2, max_duration_seconds=None, active=False,
            )
            first_job = str(uuid.uuid4())
            second_job = str(uuid.uuid4())
            with self.assertRaisesRegex(PXEAdmissionError, "requires the coordinator address and port"):
                admission.start_job(first_job, "interactive")
            admission.start_job(
                first_job, "interactive",
                coordinator_address="192.0.2.10", coordinator_port=9443,
            )
            admission.admit("aa:bb:cc:dd:ee:01")
            admission.stop_job(first_job)
            admission.start_job(second_job, "unattended")
            self.assertEqual(admission.status()["job_id"], second_job)
            self.assertEqual(admission.status()["clients_served"], 0)

    def test_interactive_admission_returns_job_scoped_live_boot_script(self):
        import uuid
        with tempfile.TemporaryDirectory() as tmp:
            admission = PXEAdmission(
                str(Path(tmp) / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/",
                boot_script_path=str(Path(tmp) / "unattended.ipxe"),
                max_clients=4, max_duration_seconds=120,
            )
            admission.start_job(
                str(uuid.uuid4()), "interactive",
                coordinator_address="192.0.2.10", coordinator_port=9443,
            )
            handler = type("InteractiveHandler", (_Handler,), {"admission": admission})
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/pxe/admit/aa:bb:cc:dd:ee:01") as response:
                    body = response.read().decode("utf-8")
                self.assertIn(
                    "feclora.pxe_mode=interactive", body,
                )
                self.assertIn("feclora.pxe_job_id=", body)
                self.assertIn("feclora.pxe_coordinator_address=192.0.2.10", body)
                self.assertIn("feclora.pxe_coordinator_port=9443", body)
                self.assertIn("feclora.pxe_client_mac=aa:bb:cc:dd:ee:01", body)
                self.assertTrue(admission.is_admitted("aa:bb:cc:dd:ee:01"))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_unlimited_profile_admits_any_valid_mac_without_counting(self):
        with tempfile.TemporaryDirectory() as tmp:
            admission = PXEAdmission(
                str(Path(tmp) / "state.json"),
                boot_url_prefix="http://192.0.2.1:8080/pxe/boot/", boot_script_path=str(Path(tmp) / "boot.ipxe"),
                max_clients=None, max_duration_seconds=None,
            )
            self.assertTrue(admission.admit("aa:bb:cc:dd:ee:01")[0])
            self.assertTrue(admission.admit("aa:bb:cc:dd:ee:02")[0])
            self.assertFalse(admission.is_admitted("aa:bb:cc:dd:ee:ff"))
            self.assertEqual(admission.status()["clients_served"], 2)
            self.assertFalse(admission.admit("not-a-mac")[0])


if __name__ == "__main__":
    unittest.main()
