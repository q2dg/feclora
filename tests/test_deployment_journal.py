import os
import tempfile
import threading
import unittest

from feclora.deployment.coordinator import (
    ClientState, CoordinatorError, DeploymentCoordinator, JobState,
)
from feclora.deployment.journal import DeploymentJournal, DeploymentJournalError
from feclora.deployment.job import DeploymentJob


JOB_ID = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
MAC = "52:54:00:12:34:56"


def make_job():
    return DeploymentJob.from_dict({
        "schema_version": 1, "job_id": JOB_ID, "operation": "restore",
        "image_id": "golden-image", "authorized_clients": [MAC],
        "network_interface": "enp1s0", "transport": "unicast",
        "multicast_group": None, "multicast_port": None,
        "start_policy": "manual", "expected_clients": None, "start_deadline": None,
    })


class DeploymentJournalTests(unittest.TestCase):
    def test_journal_rejects_nonstandard_json_numeric_constants(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            with open(path, "ab") as stream:
                stream.write(b'{"metadata":{"value":NaN}}\n')
            with self.assertRaisesRegex(DeploymentJournalError, "non-standard JSON numeric constant"):
                DeploymentJournal.inspect(path)

    def test_journal_rejects_boolean_sequence_number(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            with open(path, "rb") as stream:
                record = stream.read()
            record = record.replace(b'"sequence":1', b'"sequence":true')
            with open(path, "wb") as stream:
                stream.write(record)
            with self.assertRaisesRegex(DeploymentJournalError, "hash chain is broken"):
                DeploymentJournal.inspect(path)

    def test_journal_persists_and_verifies_hash_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            journal({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": "job_armed", "job_state": "armed",
            })
            reopened = DeploymentJournal.inspect(path)
            self.assertEqual(len(reopened.events), 2)
            self.assertEqual(reopened.latest_state()["event"], "job_armed")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_caller_cannot_mutate_event_after_append(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            payload = {
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
                "metadata": {"authorized_clients": [MAC]},
            }
            journal(payload)
            payload["metadata"]["authorized_clients"].clear()
            self.assertEqual(journal.events[0]["metadata"]["authorized_clients"], [MAC])
            reopened = DeploymentJournal.inspect(path)
            self.assertEqual(reopened.events[0]["metadata"]["authorized_clients"], [MAC])

    def test_returned_events_and_latest_state_cannot_mutate_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
                "job": {"authorized_clients": [MAC]},
            })
            exposed = journal.events
            exposed[0]["job"]["authorized_clients"].append("02:00:00:00:00:01")
            latest = journal.latest_state()
            latest["job"]["authorized_clients"].clear()
            reopened = DeploymentJournal.inspect(path)
            self.assertEqual(reopened.events[0]["job"]["authorized_clients"], [MAC])
            self.assertEqual(journal.events[0]["job"]["authorized_clients"], [MAC])

    def test_multiple_journal_instances_serialize_appends(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            first = DeploymentJournal(path, JOB_ID)
            second = DeploymentJournal(path, JOB_ID)
            first({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            second({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": "job_armed", "job_state": "armed",
            })
            first({
                "timestamp": "2026-11-08T12:00:02+00:00",
                "job_id": JOB_ID, "event": "job_running", "job_state": "running",
            })
            reopened = DeploymentJournal.inspect(path)
            self.assertEqual(
                [event["sequence"] for event in reopened.events],
                [1, 2, 3],
            )
            self.assertEqual(
                [event["event"] for event in reopened.events],
                ["job_created", "job_armed", "job_running"],
            )

    def test_concurrent_journal_instances_keep_one_hash_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journals = [
                DeploymentJournal(path, JOB_ID),
                DeploymentJournal(path, JOB_ID),
            ]
            barrier = threading.Barrier(len(journals))
            errors = []

            def append_events(index, journal):
                try:
                    barrier.wait()
                    for event_number in range(10):
                        journal({
                            "timestamp": f"2026-11-08T12:00:{event_number:02d}+00:00",
                            "job_id": JOB_ID,
                            "event": f"writer_{index}",
                            "job_state": "created",
                        })
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=append_events, args=(index, journal))
                for index, journal in enumerate(journals)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])
            events = DeploymentJournal.inspect(path).events
            self.assertEqual(len(events), 20)
            self.assertEqual(
                [event["sequence"] for event in events],
                list(range(1, 21)),
            )

    def test_partial_append_failure_rolls_back_to_last_valid_record(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            original_size = os.path.getsize(path)
            real_write = os.write
            calls = 0

            def partial_then_fail(fd, payload):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return real_write(fd, payload[:max(1, len(payload) // 2)])
                raise OSError(28, "simulated journal disk full")

            with patch("feclora.deployment.journal.os.write", side_effect=partial_then_fail):
                with self.assertRaisesRegex(DeploymentJournalError, "cannot persist deployment event"):
                    journal({
                        "timestamp": "2026-11-08T12:00:01+00:00",
                        "job_id": JOB_ID, "event": "job_armed", "job_state": "armed",
                    })
            self.assertEqual(os.path.getsize(path), original_size)
            reopened = DeploymentJournal.inspect(path)
            self.assertEqual(len(reopened.events), 1)
            self.assertEqual(reopened.latest_state()["event"], "job_created")

    def test_journal_rejects_tampered_event(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            with open(path, "rb") as stream:
                payload = stream.read()
            with open(path, "wb") as stream:
                stream.write(payload.replace(b"created", b"changed"))
            with self.assertRaisesRegex(DeploymentJournalError, "hash mismatch"):
                DeploymentJournal(path, JOB_ID)

    def test_journal_rejects_truncated_final_record_without_newline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            with open(path, "rb") as stream:
                payload = stream.read()
            with open(path, "wb") as stream:
                stream.write(payload[:-1])
            with self.assertRaisesRegex(DeploymentJournalError, "incomplete event record"):
                DeploymentJournal(path, JOB_ID)

    def test_journal_rejects_hard_link_during_inspection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            alias = os.path.join(directory, "alias.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            os.link(path, alias)
            with self.assertRaisesRegex(DeploymentJournalError, "permissions or ownership are unsafe"):
                DeploymentJournal.inspect(path)

    def test_journal_rejects_hard_link_when_reopened(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            alias = os.path.join(directory, "alias.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            os.link(path, alias)
            with self.assertRaisesRegex(DeploymentJournalError, "private regular file"):
                DeploymentJournal(path, JOB_ID)

    def test_journal_rejects_hard_link_before_appending(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            alias = os.path.join(directory, "alias.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
            })
            original_size = os.path.getsize(path)
            os.link(path, alias)
            with self.assertRaisesRegex(DeploymentJournalError, "permissions or ownership are unsafe"):
                journal({
                    "timestamp": "2026-11-08T12:00:01+00:00",
                    "job_id": JOB_ID, "event": "job_armed", "job_state": "armed",
                })
            self.assertEqual(os.path.getsize(path), original_size)

    def test_journal_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "target")
            path = os.path.join(directory, "job.jsonl")
            with open(target, "w", encoding="ascii") as stream:
                stream.write("")
            os.symlink(target, path)
            with self.assertRaises(DeploymentJournalError):
                DeploymentJournal(path, JOB_ID)

    def test_coordinator_rejects_non_boolean_result_and_normalizes_detail(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            with self.assertRaisesRegex(CoordinatorError, "must be boolean"):
                coordinator.report_result(MAC, success=1)
            with self.assertRaisesRegex(CoordinatorError, "must be text"):
                coordinator.report_result(MAC, success=True, detail={"unexpected": True})
            detail = "x" * 600
            result = coordinator.report_result(MAC, success=False, detail=detail)
            self.assertEqual(len(result.detail), 512)
            self.assertEqual(journal.latest_state()["detail"], "x" * 512)

    def test_coordinator_persists_every_transition_before_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.report_result(MAC, success=True, detail="verified")
            self.assertEqual(coordinator.state, JobState.COMPLETED)
            self.assertEqual(
                [event["event"] for event in journal.events],
                [
                    "job_created", "client_connected", "client_ready",
                    "job_armed", "client_running", "client_result",
                ],
            )
            self.assertEqual(journal.latest_state()["job_state"], "completed")

    def test_recovery_report_rejects_invalid_or_timezone_naive_event_timestamp(self):
        for timestamp in ("not-a-timestamp", "2026-11-08T12:00:01"):
            with self.subTest(timestamp=timestamp), tempfile.TemporaryDirectory() as directory:
                journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
                DeploymentCoordinator(make_job(), event_sink=journal)
                journal({
                    "timestamp": timestamp,
                    "job_id": JOB_ID, "event": "service_started", "job_state": "created",
                })
                with self.assertRaisesRegex(DeploymentJournalError, "timestamp"):
                    journal.recovery_report()

    def test_recovery_report_rejects_client_not_authorized_by_job(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
                "job": make_job().to_dict(),
            })
            journal({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": "client_connected", "job_state": "created",
                "client_mac": "02:00:00:00:00:01", "client_state": "connected",
            })
            with self.assertRaisesRegex(DeploymentJournalError, "not authorized"):
                journal.recovery_report()

    def test_recovery_report_rejects_client_event_without_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
                "job": make_job().to_dict(),
            })
            journal({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": "client_connected", "job_state": "created",
                "client_state": "connected",
            })
            with self.assertRaisesRegex(DeploymentJournalError, "no client identity"):
                journal.recovery_report()

    def test_recovery_report_rejects_non_text_client_detail(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            journal({
                "timestamp": "2026-11-08T12:00:00+00:00",
                "job_id": JOB_ID, "event": "job_created", "job_state": "created",
                "job": make_job().to_dict(),
            })
            journal({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": "client_connected", "job_state": "created",
                "client_mac": MAC, "client_state": "connected", "detail": {"unexpected": True},
            })
            with self.assertRaisesRegex(DeploymentJournalError, "invalid Client detail"):
                journal.recovery_report()

    def test_recovery_report_reconstructs_interrupted_job_without_resuming(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            report = DeploymentJournal.inspect(path).recovery_report()
            self.assertTrue(report["interrupted"])
            self.assertFalse(report["automatic_resume"])
            self.assertEqual(report["job_state"], "running")
            self.assertEqual(report["clients"][MAC]["state"], "running")
            self.assertEqual(report["job"]["job_id"], JOB_ID)
    def test_recovery_report_retains_last_durable_client_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            journal({
                "timestamp": "2026-11-08T12:00:02+00:00",
                "job_id": JOB_ID, "event": "client_progress", "job_state": "running",
                "client_mac": MAC, "client_state": "running",
                "progress": {
                    "phase": "restore", "completed_bytes": 1048576,
                    "total_bytes": 4194304, "bytes_per_second": 512.0,
                    "updated_at": "2026-11-08T12:00:02+00:00",
                },
            })
            report = DeploymentJournal.inspect(path).recovery_report()
            self.assertTrue(report["interrupted"])
            self.assertFalse(report["automatic_resume"])
            self.assertEqual(report["progress"][MAC]["completed_bytes"], 1048576)

    def test_recovery_report_keeps_server_multicast_sender_progress_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            journal({
                "timestamp": "2026-11-08T12:00:02+00:00",
                "job_id": JOB_ID, "event": "server_progress", "job_state": "running",
                "progress": {
                    "phase": "clone", "completed_bytes": 4096,
                    "total_bytes": 8192, "bytes_per_second": 1024.0,
                    "updated_at": "2026-11-08T12:00:02+00:00",
                },
            })
            report = DeploymentJournal.inspect(path).recovery_report()
            self.assertTrue(report["interrupted"])
            self.assertEqual(report["server_progress"]["completed_bytes"], 4096)
            self.assertEqual(report["progress"], {})

    def test_recovery_report_accepts_durable_remote_clone_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            journal({
                "timestamp": "2026-11-08T12:00:02+00:00",
                "job_id": JOB_ID, "event": "client_progress", "job_state": "running",
                "client_mac": MAC, "client_state": "running",
                "progress": {
                    "phase": "clone", "completed_bytes": 4096,
                    "total_bytes": 8192, "bytes_per_second": 1024.0,
                    "updated_at": "2026-11-08T12:00:02+00:00",
                },
            })
            report = DeploymentJournal.inspect(path).recovery_report()
            self.assertTrue(report["interrupted"])
            self.assertEqual(report["progress"][MAC]["phase"], "clone")
            self.assertEqual(report["progress"][MAC]["completed_bytes"], 4096)

    def test_coordinator_rehydrates_interrupted_state_without_resuming(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)

            reopened = DeploymentJournal.inspect(path)
            recovered = DeploymentCoordinator.from_journal(make_job(), reopened)

            self.assertEqual(recovered.state, JobState.RUNNING)
            self.assertEqual(recovered.clients()[0].state, ClientState.RUNNING)
            self.assertEqual(len(reopened.events), 5)
            with self.assertRaisesRegex(CoordinatorError, "newly created"):
                recovered.arm()
            self.assertEqual(len(reopened.events), 5)


    def test_multiclient_recovery_preserves_each_terminal_and_inflight_result(self):
        second_mac = "52:54:00:12:34:57"
        job = DeploymentJob.from_dict({
            **make_job().to_dict(),
            "authorized_clients": [MAC, second_mac],
        })
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(job, event_sink=journal)
            for mac in (MAC, second_mac):
                coordinator.register_client(mac)
                coordinator.mark_ready(mac)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.mark_running(second_mac)
            coordinator.report_result(MAC, success=True, detail="image verified")
            journal({
                "timestamp": "2026-11-08T12:00:03+00:00",
                "job_id": JOB_ID, "event": "client_progress", "job_state": "running",
                "client_mac": second_mac, "client_state": "running",
                "progress": {
                    "phase": "restore", "completed_bytes": 2048,
                    "total_bytes": 8192, "bytes_per_second": 256.0,
                    "updated_at": "2026-11-08T12:00:03+00:00",
                },
            })

            reopened = DeploymentJournal.inspect(path)
            report = reopened.recovery_report()
            recovered = DeploymentCoordinator.from_journal(job, reopened)

            self.assertTrue(report["interrupted"])
            self.assertFalse(report["automatic_resume"])
            self.assertEqual(report["job_state"], "running")
            self.assertEqual(report["clients"][MAC]["state"], "succeeded")
            self.assertEqual(report["clients"][second_mac]["state"], "running")
            self.assertEqual(report["progress"][second_mac]["completed_bytes"], 2048)
            recovered_clients = {item.mac_address: item.state for item in recovered.clients()}
            self.assertEqual(recovered_clients[MAC], ClientState.SUCCEEDED)
            self.assertEqual(recovered_clients[second_mac], ClientState.RUNNING)
            with self.assertRaisesRegex(CoordinatorError, "newly created"):
                recovered.arm()
            self.assertEqual(len(reopened.events), report["event_count"])

    def test_partial_client_disconnect_keeps_job_running_until_remaining_client_finishes(self):
        second_mac = "52:54:00:12:34:57"
        job = DeploymentJob.from_dict({
            **make_job().to_dict(),
            "authorized_clients": [MAC, second_mac],
        })
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(job, event_sink=journal)
            for mac in (MAC, second_mac):
                coordinator.register_client(mac)
                coordinator.mark_ready(mac)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.mark_running(second_mac)

            disconnected = coordinator.disconnect_client(
                MAC, detail="connection lost during restore"
            )
            self.assertEqual(disconnected.state, ClientState.DISCONNECTED)
            self.assertEqual(coordinator.state, JobState.RUNNING)
            self.assertEqual(
                coordinator.summary()["running"], 1,
            )

            coordinator.report_result(
                second_mac, success=True, detail="restore verified"
            )
            self.assertEqual(coordinator.state, JobState.FAILED)

            reopened = DeploymentJournal.inspect(path)
            report = reopened.recovery_report()
            recovered = DeploymentCoordinator.from_journal(job, reopened)
            recovered_states = {
                item.mac_address: item.state for item in recovered.clients()
            }
            self.assertEqual(report["job_state"], "failed")
            self.assertEqual(report["clients"][MAC]["state"], "disconnected")
            self.assertEqual(report["clients"][second_mac]["state"], "succeeded")
            self.assertEqual(recovered_states[MAC], ClientState.DISCONNECTED)
            self.assertEqual(recovered_states[second_mac], ClientState.SUCCEEDED)
            self.assertFalse(report["automatic_resume"])

    def test_multicast_partial_results_are_durable_per_client(self):
        second_mac = "52:54:00:12:34:57"
        payload = make_job().to_dict()
        payload.update({
            "authorized_clients": [MAC, second_mac],
            "transport": "multicast",
            "multicast_group": "239.10.10.10",
            "multicast_port": 9000,
        })
        job = DeploymentJob.from_dict(payload)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(job, event_sink=journal)
            for mac in (MAC, second_mac):
                coordinator.register_client(mac)
                coordinator.mark_ready(mac)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.mark_running(second_mac)
            coordinator.report_result(
                MAC, success=True, detail="multicast image verified",
            )
            self.assertEqual(coordinator.state, JobState.RUNNING)
            coordinator.report_result(
                second_mac, success=False, detail="receiver read-back mismatch",
            )
            self.assertEqual(coordinator.state, JobState.FAILED)

            reopened = DeploymentJournal.inspect(path)
            report = reopened.recovery_report()
            recovered = DeploymentCoordinator.from_journal(job, reopened)
            states = {item.mac_address: item.state for item in recovered.clients()}
            self.assertEqual(report["job_state"], "failed")
            self.assertEqual(report["clients"][MAC]["state"], "succeeded")
            self.assertEqual(report["clients"][second_mac]["state"], "failed")
            self.assertEqual(states[MAC], ClientState.SUCCEEDED)
            self.assertEqual(states[second_mac], ClientState.FAILED)
            self.assertFalse(report["automatic_resume"])

    def test_recovery_report_rejects_terminal_client_state_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.report_result(MAC, success=True, detail="read-back verified")
            journal({
                "timestamp": "2026-11-08T12:00:04+00:00",
                "job_id": JOB_ID, "event": "client_disconnected",
                "job_state": "completed", "client_mac": MAC,
                "client_state": "disconnected", "detail": "late socket timeout",
            })
            with self.assertRaisesRegex(DeploymentJournalError, "invalid Client state transition"):
                journal.recovery_report()

    def test_recovery_report_rejects_progress_after_terminal_client_result(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.report_result(MAC, success=True, detail="read-back verified")
            journal({
                "timestamp": "2026-11-08T12:00:04+00:00",
                "job_id": JOB_ID, "event": "client_progress",
                "job_state": "completed", "client_mac": MAC,
                "client_state": "running",
                "progress": {
                    "phase": "restore", "completed_bytes": 4096,
                    "total_bytes": 4096, "bytes_per_second": 1024.0,
                    "updated_at": "2026-11-08T12:00:04+00:00",
                },
            })
            with self.assertRaisesRegex(DeploymentJournalError, "progress outside a running Client state"):
                journal.recovery_report()

    def test_recovery_report_rejects_completed_job_with_failed_client(self):
        second_mac = "52:54:00:12:34:57"
        job = DeploymentJob.from_dict({
            **make_job().to_dict(), "authorized_clients": [MAC, second_mac],
        })
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            coordinator = DeploymentCoordinator(job, event_sink=journal)
            for mac in (MAC, second_mac):
                coordinator.register_client(mac)
                coordinator.mark_ready(mac)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.mark_running(second_mac)
            coordinator.report_result(MAC, success=True, detail="verified")
            coordinator.report_result(second_mac, success=False, detail="read-back mismatch")
            events = list(journal.events)
            # Tamper with the final event's semantic state, then rebuild a valid
            # hash chain through a fresh journal writer to test semantic checks.
            journal_path = journal.path
            payload = [dict(event) for event in events]
            payload[-1]["job_state"] = "completed"
            with open(journal_path, "wb") as stream:
                stream.write(b"")
            forged = DeploymentJournal(journal_path, JOB_ID)
            for event in payload:
                event.pop("sequence", None)
                event.pop("previous_hash", None)
                event.pop("event_hash", None)
                forged(event)
            with self.assertRaisesRegex(DeploymentJournalError, "completed deployment job"):
                forged.recovery_report()

    def test_recovery_report_rejects_unhashable_event_type(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            DeploymentCoordinator(make_job(), event_sink=journal)
            journal({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": ["not", "a", "string"],
                "job_state": "created",
            })
            with self.assertRaisesRegex(DeploymentJournalError, "invalid job state"):
                journal.recovery_report()

    def test_recovery_report_rejects_job_state_incompatible_with_event(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            events = [dict(event) for event in journal.events]
            events[-1]["job_state"] = "armed"
            with open(path, "wb") as stream:
                stream.write(b"")
            forged = DeploymentJournal(path, JOB_ID)
            for event in events:
                event.pop("sequence", None)
                event.pop("previous_hash", None)
                event.pop("event_hash", None)
                forged(event)
            with self.assertRaisesRegex(DeploymentJournalError, "invalid job state"):
                forged.recovery_report()

    def test_recovery_report_rejects_running_job_after_all_clients_are_terminal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.report_result(MAC, success=True, detail="read-back verified")
            events = [dict(event) for event in journal.events]
            events[-1]["job_state"] = "running"
            with open(path, "wb") as stream:
                stream.write(b"")
            forged = DeploymentJournal(path, JOB_ID)
            for event in events:
                event.pop("sequence", None)
                event.pop("previous_hash", None)
                event.pop("event_hash", None)
                forged(event)
            with self.assertRaisesRegex(DeploymentJournalError, "at least one nonterminal Client"):
                forged.recovery_report()

    def test_recovery_report_rejects_failed_job_with_running_client(self):
        second_mac = "52:54:00:12:34:57"
        job = DeploymentJob.from_dict({
            **make_job().to_dict(), "authorized_clients": [MAC, second_mac],
        })
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            coordinator = DeploymentCoordinator(job, event_sink=journal)
            for mac in (MAC, second_mac):
                coordinator.register_client(mac)
                coordinator.mark_ready(mac)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.mark_running(second_mac)
            coordinator.report_result(MAC, success=False, detail="write failed")
            events = [dict(event) for event in journal.events]
            journal_path = journal.path
            with open(journal_path, "wb") as stream:
                stream.write(b"")
            forged = DeploymentJournal(journal_path, JOB_ID)
            for event in events:
                event.pop("sequence", None)
                event.pop("previous_hash", None)
                event.pop("event_hash", None)
                forged(event)
            # Append a terminal job marker with one receiver still running.
            forged({
                "timestamp": "2026-11-08T12:00:04+00:00",
                "job_id": JOB_ID, "event": "job_failed",
                "job_state": "failed",
            })
            with self.assertRaisesRegex(DeploymentJournalError, "failed deployment job"):
                forged.recovery_report()

    def test_coordinator_rejects_journal_for_another_job(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            DeploymentCoordinator(make_job(), event_sink=journal)
            other_job = DeploymentJob.from_dict({
                **make_job().to_dict(),
                "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d480",
            })
            with self.assertRaisesRegex(CoordinatorError, "does not match"):
                DeploymentCoordinator.from_journal(other_job, journal)

    def test_operator_reconciliation_is_durable_and_never_resumes_job(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            with self.assertRaisesRegex(DeploymentJournalError, "confirmation"):
                journal.reconcile_after_operator_inspection("yes")
            report = journal.reconcile_after_operator_inspection(f"RECONCILE {JOB_ID}")
            self.assertFalse(report["interrupted"])
            self.assertTrue(report["operator_reconciled"])
            self.assertFalse(report["automatic_resume"])
            self.assertEqual(report["job_state"], "failed")
            reopened = DeploymentJournal.inspect(path).recovery_report()
            self.assertTrue(reopened["operator_reconciled"])
            self.assertEqual(reopened["last_event"], "operator_reconciled")

    def test_recovery_report_rejects_reconciliation_after_completed_job(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "job.jsonl")
            journal = DeploymentJournal(path, JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            coordinator.report_result(MAC, success=True, detail="read-back verified")
            journal({
                "timestamp": "2026-11-08T12:00:04+00:00",
                "job_id": JOB_ID, "event": "operator_reconciled",
                "job_state": "failed",
                "detail": "forged reconciliation after success",
            })
            with self.assertRaisesRegex(DeploymentJournalError, "cannot overwrite"):
                journal.recovery_report()

    def test_journal_failure_does_not_mutate_coordinator_state(self):
        def failing_sink(event):
            if event["event"] == "client_ready":
                raise OSError("disk full")
        coordinator = DeploymentCoordinator(make_job(), event_sink=failing_sink)
        coordinator.register_client(MAC)
        with self.assertRaisesRegex(CoordinatorError, "could not persist"):
            coordinator.mark_ready(MAC)
        self.assertEqual(coordinator.clients()[0].state, ClientState.CONNECTED)
        self.assertEqual(coordinator.state, JobState.CREATED)

    def test_fresh_job_definition_is_not_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            DeploymentCoordinator(make_job(), event_sink=journal)
            report = journal.recovery_report()
            self.assertFalse(report["interrupted"])
            self.assertEqual(report["event_count"], 1)

    def test_cancelled_unarmed_job_with_connected_clients_is_not_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.cancel()

            report = DeploymentJournal.inspect(journal.path).recovery_report()

            self.assertEqual(report["job_state"], "cancelled")
            self.assertFalse(report["interrupted"])
            self.assertEqual(report["clients"][MAC]["state"], "ready")
            self.assertFalse(report["automatic_resume"])

    def test_legacy_cancelled_armed_job_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            coordinator = DeploymentCoordinator(make_job(), event_sink=journal)
            coordinator.register_client(MAC)
            coordinator.mark_ready(MAC)
            coordinator.arm()
            coordinator.mark_running(MAC)
            journal({
                "timestamp": "2026-11-08T12:00:03+00:00",
                "job_id": JOB_ID, "event": "job_cancelled",
                "job_state": "cancelled",
            })

            report = DeploymentJournal.inspect(journal.path).recovery_report()

            self.assertEqual(report["job_state"], "cancelled")
            self.assertTrue(report["interrupted"])
            self.assertEqual(report["clients"][MAC]["state"], "running")
            self.assertFalse(report["automatic_resume"])

    def test_service_crash_before_client_connect_is_interrupted(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            DeploymentCoordinator(make_job(), event_sink=journal)
            journal({
                "timestamp": "2026-11-08T12:00:01+00:00",
                "job_id": JOB_ID, "event": "service_started", "job_state": "created",
            })
            self.assertTrue(journal.recovery_report()["interrupted"])

    def test_service_stop_cannot_hide_a_previously_armed_job(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            DeploymentCoordinator(make_job(), event_sink=journal)
            for event, state in (
                ("service_started", "created"),
                ("job_armed", "armed"),
                # A stale or inconsistent stop record must not erase durable
                # evidence that this job crossed the destructive-operation barrier.
                ("service_stopped", "created"),
            ):
                journal({
                    "timestamp": "2026-11-08T12:00:01+00:00",
                    "job_id": JOB_ID, "event": event, "job_state": state,
                })
            report = journal.recovery_report()
            self.assertTrue(report["interrupted"])
            self.assertFalse(report["automatic_resume"])

    def test_clean_unarmed_service_stop_is_restartable(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = DeploymentJournal(os.path.join(directory, "job.jsonl"), JOB_ID)
            DeploymentCoordinator(make_job(), event_sink=journal)
            for event in ("service_started", "service_stopped"):
                journal({
                    "timestamp": "2026-11-08T12:00:01+00:00",
                    "job_id": JOB_ID, "event": event, "job_state": "created",
                })
            self.assertFalse(journal.recovery_report()["interrupted"])


if __name__ == "__main__":
    unittest.main()
