from __future__ import annotations

import unittest
from uuid import UUID

from feclora.deployment.job_builder import build_job_definition
from feclora.deployment.job import JobValidationError, DeploymentJob


CLIENT = "52:54:00:12:34:56"


class DeploymentJobBuilderTests(unittest.TestCase):
    def test_builds_canonical_unicast_restore(self):
        payload = build_job_definition(
            operation="restore", target_type="disk",
            authorized_clients=CLIENT, image_id="fedora-golden",
            repository_id="nas-images", network_interface="enp1s0",
        )
        self.assertEqual(payload["operation"], "restore")
        self.assertEqual(payload["authorized_clients"], [CLIENT])
        self.assertEqual(payload["repository_id"], "nas-images")
        UUID(payload["job_id"])
        self.assertEqual(DeploymentJob.from_dict(payload).to_dict(), payload)

    def test_clone_uses_source_instead_of_image(self):
        payload = build_job_definition(
            operation="clone", target_type="disk",
            authorized_clients=CLIENT, source_device="/dev/nvme0n1",
        )
        self.assertIsNone(payload["image_id"])
        self.assertEqual(payload["source_device"], "/dev/nvme0n1")

    def test_expected_client_policy_is_bounded_by_allowlist(self):
        payload = build_job_definition(
            operation="restore", target_type="disk",
            authorized_clients=f"{CLIENT},52:54:00:12:34:57",
            image_id="golden", start_policy="expected_clients",
            expected_clients="2",
        )
        self.assertEqual(payload["expected_clients"], 2)
        with self.assertRaises(JobValidationError):
            build_job_definition(
                operation="restore", target_type="disk",
                authorized_clients=CLIENT, image_id="golden",
                start_policy="expected_clients", expected_clients="2",
            )

    def test_visual_builder_creates_unattended_partition_target_map(self):
        payload = build_job_definition(
            operation="restore", target_type="partition",
            authorized_clients=CLIENT, image_id="partition-image",
            repository_id="nas-images", network_interface="enp1s0",
            start_policy="automatic", confirm_destructive=True,
            target_bindings=f"{CLIENT}=parent-wwn||partition-guid",
        )
        self.assertEqual(payload["target_type"], "partition")
        self.assertEqual(payload["target_bindings"][CLIENT], {
            "wwn": "parent-wwn", "serial": None, "partuuid": "partition-guid",
        })

    def test_visual_builder_creates_dynamic_unattended_pxe_job_without_mac_or_target_maps(self):
        payload = build_job_definition(
            operation="restore", target_type="disk",
            authorized_clients="", image_id="fleet-image",
            repository_id="nas-images", boot_method="pxe",
            admission_mode="unattended", max_clients=24,
            max_duration_seconds=900, confirm_destructive=True,
        )
        self.assertEqual(payload["boot_method"], "pxe")
        self.assertEqual(payload["admission_mode"], "unattended")
        self.assertEqual(payload["start_policy"], "automatic")
        self.assertEqual(payload["authorized_clients"], [])
        self.assertNotIn("target_bindings", payload)
        self.assertEqual(payload["network_interface"], "auto")

    def test_visual_builder_creates_interactive_pxe_job_with_manual_arm(self):
        payload = build_job_definition(
            operation="restore", target_type="disk",
            authorized_clients="", image_id="fleet-image",
            repository_id="nas-images", boot_method="pxe",
            admission_mode="interactive", max_clients=None,
            max_duration_seconds=900, confirm_destructive=True,
        )
        self.assertEqual(payload["start_policy"], "manual")
        self.assertEqual(payload["max_clients"], None)
        self.assertEqual(payload["max_duration_seconds"], 900)

    def test_job_id_can_be_kept_stable_across_form_preview_updates(self):
        job_id = "7e4f2e7d-71d7-4e31-bb7f-7c7b1c33b29e"
        first = build_job_definition(
            operation="restore", target_type="disk",
            authorized_clients=CLIENT, image_id="golden", job_id=job_id,
        )
        second = build_job_definition(
            operation="restore", target_type="disk",
            authorized_clients=CLIENT, image_id="golden-2", job_id=job_id,
        )
        self.assertEqual(first["job_id"], second["job_id"])

    def test_remote_save_requires_client_side_repository_id(self):
        with self.assertRaisesRegex(ValueError, "Client-side repository"):
            build_job_definition(
                operation="save", target_type="disk",
                authorized_clients="52:54:00:12:34:56",
                image_id="golden", network_interface="enp1s0",
            )

    def test_multicast_restore_allocates_group_and_port_without_operator_input(self):
        job_id = "7e4f2e7d-71d7-4e31-bb7f-7c7b1c33b29e"
        payload = build_job_definition(
            operation="restore", target_type="disk", transport="multicast",
            authorized_clients=f"{CLIENT},52:54:00:12:34:57",
            image_id="golden", job_id=job_id,
        )
        self.assertEqual(payload["transport"], "multicast")
        self.assertTrue(payload["multicast_group"].startswith("239."))
        self.assertEqual(payload["multicast_port"] % 2, 0)
        self.assertEqual(payload["multicast_port"] >= 1024, True)
        again = build_job_definition(
            operation="restore", target_type="disk", transport="multicast",
            authorized_clients=f"{CLIENT},52:54:00:12:34:57",
            image_id="golden", job_id=job_id,
        )
        self.assertEqual(payload["multicast_group"], again["multicast_group"])
        self.assertEqual(payload["multicast_port"], again["multicast_port"])


    def test_automatic_restore_allocates_multicast_settings_for_negotiation(self):
        payload = build_job_definition(
            operation="restore", target_type="disk", transport="auto",
            authorized_clients=f"{CLIENT},52:54:00:12:34:57",
            image_id="golden",
        )
        self.assertEqual(payload["transport"], "auto")
        self.assertTrue(payload["multicast_group"].startswith("239."))
        self.assertEqual(payload["multicast_port"] % 2, 0)
        self.assertEqual(DeploymentJob.from_dict(payload).transport, "auto")


if __name__ == "__main__":
    unittest.main()
