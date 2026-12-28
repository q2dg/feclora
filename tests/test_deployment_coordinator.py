import unittest
from datetime import datetime, timezone

from feclora.deployment.coordinator import (
    ClientState,
    CoordinatorError,
    DeploymentCoordinator,
    JobState,
)
from feclora.deployment.job import DeploymentJob


def make_job(**changes):
    payload = {
        "schema_version": 2,
        "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
        "operation": "restore",
        "image_id": "golden-image",
        "authorized_clients": [
            "52:54:00:12:34:56",
            "52:54:00:12:34:57",
        ],
        "network_interface": "enp1s0",
        "transport": "unicast",
        "start_policy": "manual",
        "expected_clients": None,
        "start_deadline": None,
    }
    payload.update(changes)
    return DeploymentJob.from_dict(payload)


class DeploymentCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.coordinator = DeploymentCoordinator(make_job())

    def connect(self, mac="52:54:00:12:34:56"):
        self.coordinator.register_client(mac)
        self.coordinator.mark_ready(mac)

    def test_rejects_clients_outside_job_allowlist(self):
        with self.assertRaisesRegex(CoordinatorError, "allowlist"):
            self.coordinator.register_client("52:54:00:12:34:99")

    def test_requires_ready_client_before_manual_arm(self):
        with self.assertRaisesRegex(CoordinatorError, "condition"):
            self.coordinator.arm()
        self.connect()
        self.coordinator.arm()
        self.assertEqual(self.coordinator.state, JobState.ARMED)

    def test_expected_client_threshold(self):
        coordinator = DeploymentCoordinator(make_job(
            start_policy="expected_clients", expected_clients=2
        ))
        for mac in ("52:54:00:12:34:56", "52:54:00:12:34:57"):
            coordinator.register_client(mac)
            coordinator.mark_ready(mac)
        self.assertTrue(coordinator.can_start())
        coordinator.arm()
        self.assertEqual(coordinator.state, JobState.ARMED)

    def test_expected_client_threshold_can_start_with_a_ready_subset(self):
        coordinator = DeploymentCoordinator(make_job(
            start_policy="expected_clients", expected_clients=1
        ))
        coordinator.register_client("52:54:00:12:34:56")
        coordinator.mark_ready("52:54:00:12:34:56")
        self.assertTrue(coordinator.can_start())
        coordinator.arm()
        self.assertEqual(coordinator.state, JobState.ARMED)

    def test_clone_requires_every_selected_client_ready_even_with_threshold(self):
        coordinator = DeploymentCoordinator(make_job(
            operation="clone", image_id=None, source_device="/dev/sda",
            start_policy="expected_clients", expected_clients=1,
        ))
        first, second = "52:54:00:12:34:56", "52:54:00:12:34:57"
        coordinator.register_client(first)
        coordinator.mark_ready(first)
        self.assertFalse(coordinator.can_start())
        with self.assertRaisesRegex(CoordinatorError, "condition"):
            coordinator.arm()
        coordinator.register_client(second)
        coordinator.mark_ready(second)
        self.assertTrue(coordinator.can_start())
        coordinator.arm()
        self.assertEqual(coordinator.state, JobState.ARMED)

    def test_clone_manual_start_waits_for_all_selected_clients(self):
        coordinator = DeploymentCoordinator(make_job(
            operation="clone", image_id=None, source_device="/dev/sda",
        ))
        self.connect_with(coordinator)
        self.assertFalse(coordinator.can_start())
        coordinator.register_client("52:54:00:12:34:57")
        coordinator.mark_ready("52:54:00:12:34:57")
        self.assertTrue(coordinator.can_start())


    def test_automatic_policy_arms_only_after_every_authorized_client_is_ready(self):
        coordinator = DeploymentCoordinator(make_job(
            boot_method="iso", confirm_destructive=True,
            network_interface="enp1s0", transport="unicast",
            repository_id="nas-images", start_policy="automatic",
            target_bindings={
                "52:54:00:12:34:56": {"wwn": "wwn-1", "serial": None},
                "52:54:00:12:34:57": {"wwn": "wwn-2", "serial": None},
            },
        ))
        first, second = "52:54:00:12:34:56", "52:54:00:12:34:57"
        coordinator.register_client(first)
        coordinator.mark_ready(first)
        self.assertFalse(coordinator.can_start())
        coordinator.register_client(second)
        self.assertFalse(coordinator.can_start())
        coordinator.mark_ready(second)
        self.assertTrue(coordinator.can_start())
        coordinator.arm()
        self.assertEqual(coordinator.state, JobState.ARMED)


    def test_automatic_unicast_does_not_start_if_an_authorized_client_disconnects(self):
        first, second = "52:54:00:12:34:56", "52:54:00:12:34:57"
        coordinator = DeploymentCoordinator(make_job(
            boot_method="iso", confirm_destructive=True,
            network_interface="enp1s0", transport="unicast",
            repository_id="nas-images", start_policy="automatic",
            target_bindings={
                first: {"wwn": "wwn-1", "serial": None},
                second: {"wwn": "wwn-2", "serial": None},
            },
        ))
        coordinator.register_client(first)
        coordinator.mark_ready(first)
        coordinator.register_client(second)
        coordinator.disconnect_client(second, "lost before receiver READY")
        self.assertFalse(coordinator.can_start())
        with self.assertRaisesRegex(CoordinatorError, "start condition"):
            coordinator.arm()

    def _pxe_job(self, admission_mode="unattended"):
        return make_job(
            authorized_clients=[], boot_method="pxe", network_interface="auto",
            repository_id="nas-images", confirm_destructive=True,
            admission_mode=admission_mode,
            start_policy="automatic" if admission_mode == "unattended" else "manual",
            max_clients=4, max_duration_seconds=120,
        )

    def test_pxe_clients_join_dynamically_and_wait_until_admission_closes(self):
        coordinator = DeploymentCoordinator(self._pxe_job())
        mac = "52:54:00:12:34:99"
        coordinator.register_client(mac)
        coordinator.mark_ready(mac)
        coordinator.set_admitted_client_count(1)
        self.assertFalse(coordinator.can_start())
        self.assertTrue(coordinator.close_admission())
        self.assertFalse(coordinator.close_admission())
        self.assertTrue(coordinator.can_start())
        coordinator.arm()
        self.assertEqual(coordinator.state, JobState.ARMED)

    def test_pxe_admitted_client_can_connect_after_window_closes_but_new_client_cannot(self):
        coordinator = DeploymentCoordinator(self._pxe_job())
        coordinator.close_admission()
        late = "52:54:00:12:34:99"
        with self.assertRaisesRegex(CoordinatorError, "admission is closed"):
            coordinator.register_client(late)
        coordinator.register_client(late, admitted_before_close=True)
        coordinator.mark_ready(late)
        coordinator.set_admitted_client_count(1)
        self.assertTrue(coordinator.can_start())

    def test_unattended_pxe_waits_until_every_admitted_client_is_ready(self):
        coordinator = DeploymentCoordinator(self._pxe_job())
        first = "52:54:00:12:34:91"
        second = "52:54:00:12:34:92"
        coordinator.register_client(first)
        coordinator.register_client(second)
        coordinator.mark_ready(first)
        coordinator.set_admitted_client_count(2)
        coordinator.close_admission()
        self.assertFalse(coordinator.can_start())
        coordinator.mark_ready(second)
        self.assertTrue(coordinator.can_start())

    def test_interactive_pxe_waits_for_operator_after_admission_closes(self):
        coordinator = DeploymentCoordinator(self._pxe_job("interactive"))
        coordinator.register_client("52:54:00:12:34:99")
        coordinator.mark_ready("52:54:00:12:34:99")
        coordinator.set_admitted_client_count(1)
        self.assertFalse(coordinator.can_start())
        coordinator.close_admission()
        self.assertTrue(coordinator.can_start())
        self.assertEqual(coordinator.state, JobState.CREATED)

    def test_deadline_policy_uses_injected_clock(self):
        coordinator = DeploymentCoordinator(
            make_job(
                start_policy="deadline",
                start_deadline="2030-01-01T12:00:00Z",
            ),
            clock=lambda: datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc),
        )
        self.connect_with(coordinator)
        self.assertTrue(coordinator.can_start())
        coordinator.arm()

    def connect_with(self, coordinator):
        mac = "52:54:00:12:34:56"
        coordinator.register_client(mac)
        coordinator.mark_ready(mac)

    def test_cannot_arm_or_join_after_arm(self):
        self.connect()
        self.coordinator.arm()
        with self.assertRaisesRegex(CoordinatorError, "after the job is armed"):
            self.coordinator.register_client("52:54:00:12:34:57")

    def test_tracks_success_and_failure_per_client(self):
        self.connect()
        self.coordinator.arm()
        self.coordinator.mark_running("52:54:00:12:34:56")
        result = self.coordinator.report_result(
            "52:54:00:12:34:56", success=True, detail="verified"
        )
        self.assertEqual(result.state, ClientState.SUCCEEDED)
        self.assertEqual(self.coordinator.state, JobState.COMPLETED)
        self.assertEqual(self.coordinator.summary()["succeeded"], 1)

    def test_any_failed_client_fails_the_job(self):
        self.connect()
        self.coordinator.arm()
        self.coordinator.mark_running("52:54:00:12:34:56")
        self.coordinator.report_result(
            "52:54:00:12:34:56", success=False, detail="write error"
        )
        self.assertEqual(self.coordinator.state, JobState.FAILED)

    def test_disconnect_of_all_clients_fails_armed_job(self):
        self.connect()
        self.coordinator.arm()
        self.coordinator.disconnect_client(
            "52:54:00:12:34:56", detail="link lost"
        )
        self.assertEqual(self.coordinator.state, JobState.FAILED)

    def test_disconnect_detail_is_validated_and_bounded_before_state_change(self):
        self.connect()
        with self.assertRaisesRegex(CoordinatorError, "disconnect detail must be text"):
            self.coordinator.disconnect_client("52:54:00:12:34:56", detail=object())
        self.assertEqual(self.coordinator.clients()[0].state, ClientState.READY)
        result = self.coordinator.disconnect_client(
            "52:54:00:12:34:56", detail="x" * 600,
        )
        self.assertEqual(result.state, ClientState.DISCONNECTED)
        self.assertEqual(result.detail, "x" * 512)

    def test_cancellation_is_terminal_before_arm(self):
        self.connect()
        self.coordinator.cancel()
        self.assertEqual(self.coordinator.state, JobState.CANCELLED)
        self.assertEqual(self.coordinator.clients()[0].state, ClientState.READY)
        with self.assertRaisesRegex(CoordinatorError, "terminal"):
            self.coordinator.arm()

    def test_cancellation_is_rejected_after_arm_without_mutating_state(self):
        self.connect()
        self.coordinator.arm()
        with self.assertRaisesRegex(CoordinatorError, "only before the job is armed"):
            self.coordinator.cancel()
        self.assertEqual(self.coordinator.state, JobState.ARMED)

    def test_cannot_report_result_without_running(self):
        self.connect()
        with self.assertRaisesRegex(CoordinatorError, "running"):
            self.coordinator.report_result("52:54:00:12:34:56", success=True)


if __name__ == "__main__":
    unittest.main()
