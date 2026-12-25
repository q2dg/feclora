import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from feclora.deployment.control import DeploymentControlError, DeploymentControlServer
from feclora.deployment.coordinator import ClientState


MACS = (
    "02:00:00:00:00:01",
    "02:00:00:00:00:02",
    "02:00:00:00:00:03",
    "02:00:00:00:00:04",
)


class UnicastRestoreFanoutTests(unittest.TestCase):
    def make_server(self):
        server = object.__new__(DeploymentControlServer)
        server.coordinator = SimpleNamespace(
            job=SimpleNamespace(
                transport="unicast", operation="restore",
                minimum_ready_clients=4,
                authorizes_client=lambda mac: mac in MACS,
            ),
            clients=lambda: tuple(
                SimpleNamespace(mac_address=mac, state=ClientState.READY)
                for mac in MACS
            ),
        )
        server._lock = threading.RLock()
        server._sessions = {mac: object() for mac in MACS}
        return server

    def test_restore_uses_bounded_parallel_unicast_streams_and_isolates_failure(self):
        server = self.make_server()
        active = 0
        maximum_active = 0
        lock = threading.Lock()
        attempted = []

        def send(mac, repository, manifest_path):
            nonlocal active, maximum_active
            with lock:
                active += 1
                maximum_active = max(maximum_active, active)
                attempted.append(mac)
            try:
                time.sleep(0.02)
                if mac == MACS[1]:
                    raise RuntimeError("one receiver failed")
            finally:
                with lock:
                    active -= 1

        expected_results = {
            MACS[0]: "succeeded", MACS[1]: "failed",
            MACS[2]: "succeeded", MACS[3]: "succeeded",
        }
        with (
            patch.object(server, "arm_and_start", return_value=MACS),
            patch.object(server, "send_restore_image", side_effect=send),
            patch.object(server, "_record_transfer_failure") as record_failure,
            patch.object(server, "collect_results", return_value=expected_results) as collect,
        ):
            result = server.run_unicast_restore_job(
                "/repository", "/repository/image.manifest.json",
                max_concurrent_transfers=2,
            )

        self.assertEqual(set(attempted), set(MACS))
        self.assertEqual(maximum_active, 2)
        self.assertEqual(result, expected_results)
        record_failure.assert_called_once_with(MACS[1], "unicast restore transfer failed: one receiver failed")
        collect.assert_called_once_with(timeout=86400)

    def test_restore_rejects_invalid_concurrency_before_arming(self):
        server = self.make_server()
        with patch.object(server, "arm_and_start") as arm:
            with self.assertRaisesRegex(DeploymentControlError, "between 1 and 32"):
                server.run_unicast_restore_job(
                    "/repository", "/repository/image.manifest.json",
                    max_concurrent_transfers=0,
                )
        arm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
