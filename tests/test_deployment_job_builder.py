from __future__ import annotations

import unittest
from uuid import UUID

from feclora.deployment.job_builder import build_job_definition
from feclora.deployment.job import JobValidationError, DeploymentJob


CLIENT = "52:54:00:12:34:56"


class DeploymentJobBuilderTests(unittest.TestCase):
    def test_builds_canonical_unicast_restore(self):
        payload = build_job_definition(
            operation="restore", target_type="disk", transport="unicast",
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
            operation="clone", target_type="disk", transport="unicast",
            authorized_clients=CLIENT, source_device="/dev/nvme0n1",
        )
        self.assertIsNone(payload["image_id"])
        self.assertEqual(payload["source_device"], "/dev/nvme0n1")

    def test_multicast_fields_are_only_emitted_for_multicast(self):
        payload = build_job_definition(
            operation="restore", target_type="disk", transport="multicast",
            authorized_clients=CLIENT, image_id="golden",
            multicast_group="239.10.10.10", multicast_port="5000",
        )
        self.assertEqual(payload["multicast_group"], "239.10.10.10")
        self.assertEqual(payload["multicast_port"], 5000)
        unicast = build_job_definition(
            operation="restore", target_type="disk", transport="unicast",
            authorized_clients=CLIENT, image_id="golden",
        )
        self.assertNotIn("multicast_group", unicast)
        self.assertNotIn("multicast_port", unicast)

    def test_validation_rejects_bad_client_and_invalid_multicast_port(self):
        with self.assertRaises(JobValidationError):
            build_job_definition(
                operation="restore", target_type="disk", transport="unicast",
                authorized_clients="not-a-mac", image_id="golden",
            )
        with self.assertRaises(JobValidationError):
            build_job_definition(
                operation="restore", target_type="disk", transport="multicast",
                authorized_clients=CLIENT, image_id="golden",
                multicast_group="239.10.10.10", multicast_port="5001",
            )

    def test_expected_client_policy_is_bounded_by_allowlist(self):
        payload = build_job_definition(
            operation="restore", target_type="disk", transport="unicast",
            authorized_clients=f"{CLIENT},52:54:00:12:34:57",
            image_id="golden", start_policy="expected_clients",
            expected_clients="2",
        )
        self.assertEqual(payload["expected_clients"], 2)
        with self.assertRaises(JobValidationError):
            build_job_definition(
                operation="restore", target_type="disk", transport="unicast",
                authorized_clients=CLIENT, image_id="golden",
                start_policy="expected_clients", expected_clients="2",
            )

    def test_visual_builder_creates_unattended_partition_target_map(self):
        payload = build_job_definition(
            operation="restore", target_type="partition", transport="multicast",
            authorized_clients=CLIENT, image_id="partition-image",
            repository_id="nas-images", network_interface="enp1s0",
            start_policy="automatic", confirm_destructive=True,
            multicast_group="239.10.10.10", multicast_port="5000",
            target_bindings=f"{CLIENT}=parent-wwn||partition-guid",
        )
        self.assertEqual(payload["target_type"], "partition")
        self.assertEqual(payload["target_bindings"][CLIENT], {
            "wwn": "parent-wwn", "serial": None, "partuuid": "partition-guid",
        })

    def test_job_id_can_be_kept_stable_across_form_preview_updates(self):
        job_id = "7e4f2e7d-71d7-4e31-bb7f-7c7b1c33b29e"
        first = build_job_definition(
            operation="restore", target_type="disk", transport="unicast",
            authorized_clients=CLIENT, image_id="golden", job_id=job_id,
        )
        second = build_job_definition(
            operation="restore", target_type="disk", transport="unicast",
            authorized_clients=CLIENT, image_id="golden-2", job_id=job_id,
        )
        self.assertEqual(first["job_id"], second["job_id"])


if __name__ == "__main__":
    unittest.main()
