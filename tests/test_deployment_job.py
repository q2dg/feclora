import json
import unittest

from feclora.deployment.job import DeploymentJob, JobValidationError


def valid_job(**changes):
    payload = {
        "schema_version": 2,
        "job_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
        "operation": "restore",
        "image_id": "golden-image-2026",
        "authorized_clients": ["52:54:00:12:34:56", "52:54:00:12:34:57"],
        "network_interface": "enp1s0",
        "transport": "unicast",
        "start_policy": "manual",
        "expected_clients": None,
        "start_deadline": None,
    }
    payload.update(changes)
    return payload


class DeploymentJobTests(unittest.TestCase):
    def test_parses_and_normalizes_authorized_clients(self):
        job = DeploymentJob.from_dict(valid_job(authorized_clients=["52:54:00:12:34:AB"]))
        self.assertEqual(job.authorized_clients, ("52:54:00:12:34:ab",))
        self.assertTrue(job.authorizes_client("52:54:00:12:34:AB"))
        self.assertFalse(job.authorizes_client("52:54:00:12:34:AC"))

    def _pxe_job(self, **changes):
        payload = valid_job(
            authorized_clients=[], transport="unicast", network_interface="auto",
            repository_id="nas-images", boot_method="pxe",
            confirm_destructive=True, start_policy="automatic",
            admission_mode="unattended", max_clients=12,
            max_duration_seconds=300, source_size_bytes=1000,
            logical_sector_size=512,
        )
        payload.update(changes)
        return payload

    def test_pxe_job_requires_explicit_destructive_confirmation(self):
        payload = self._pxe_job(confirm_destructive=False)
        with self.assertRaisesRegex(JobValidationError, "confirm_destructive=true"):
            DeploymentJob.from_dict(payload)

    def test_pxe_job_uses_dynamic_admission_without_mac_or_target_allowlists(self):
        job = DeploymentJob.from_dict(self._pxe_job())
        self.assertEqual(job.boot_method, "pxe")
        self.assertEqual(job.authorized_clients, ())
        self.assertEqual(job.target_bindings, ())
        self.assertTrue(job.authorizes_client("52:54:00:12:34:99"))
        self.assertEqual(job.admission_mode, "unattended")
        self.assertEqual(job.max_clients, 12)
        self.assertEqual(job.max_duration_seconds, 300)
        self.assertEqual(DeploymentJob.from_json(job.to_json()), job)

    def test_pxe_job_rejects_mac_allowlists_and_per_client_target_bindings(self):
        with self.assertRaisesRegex(JobValidationError, "must not contain MAC allowlists"):
            DeploymentJob.from_dict(self._pxe_job(
                authorized_clients=["52:54:00:12:34:56"],
            ))
        with self.assertRaisesRegex(JobValidationError, "target_bindings"):
            DeploymentJob.from_dict(self._pxe_job(
                target_bindings={"52:54:00:12:34:56": {"wwn": "disk-1", "serial": None}},
            ))

    def test_pxe_admission_requires_at_least_one_limit_and_matching_mode(self):
        with self.assertRaisesRegex(JobValidationError, "requires a client limit"):
            DeploymentJob.from_dict(self._pxe_job(max_clients=None, max_duration_seconds=None))
        with self.assertRaisesRegex(JobValidationError, "start_policy"):
            DeploymentJob.from_dict(self._pxe_job(
                admission_mode="interactive", source_size_bytes=None, logical_sector_size=None,
            ))
        interactive = DeploymentJob.from_dict(self._pxe_job(
            admission_mode="interactive", start_policy="manual",
            source_size_bytes=None, logical_sector_size=None,
        ))
        self.assertEqual(interactive.admission_mode, "interactive")

    def test_automatic_transport_is_restore_only_and_round_trips(self):
        job = DeploymentJob.from_dict(valid_job(
            transport="auto", multicast_group="239.192.12.20", multicast_port=12000,
        ))
        self.assertEqual(job.transport, "auto")
        self.assertEqual(DeploymentJob.from_json(job.to_json()), job)
        with self.assertRaisesRegex(JobValidationError, "restore jobs only"):
            DeploymentJob.from_dict(valid_job(
                operation="save", transport="auto",
                authorized_clients=["52:54:00:12:34:56"],
                multicast_group="239.192.12.20", multicast_port=12000,
            ))

    def test_json_round_trip_is_canonical(self):
        job = DeploymentJob.from_dict(valid_job())
        decoded = DeploymentJob.from_json(job.to_json())
        self.assertEqual(decoded, job)
        self.assertEqual(json.loads(job.to_json())["schema_version"], 2)

    def test_partition_target_type_is_preserved_and_validated(self):
        job = DeploymentJob.from_dict(valid_job(target_type="partition"))
        self.assertEqual(job.target_type, "partition")
        self.assertEqual(DeploymentJob.from_json(job.to_json()).target_type, "partition")
        with self.assertRaisesRegex(JobValidationError, "target_type"):
            DeploymentJob.from_dict(valid_job(target_type="volume"))
        with self.assertRaisesRegex(JobValidationError, "whole disks"):
            DeploymentJob.from_dict(valid_job(operation="save", target_type="partition"))

    def test_logical_volume_save_requires_unicast(self):
        payload = valid_job(
            operation="save", target_type="logical_volume",
        )
        job = DeploymentJob.from_dict(valid_job(operation="save", target_type="logical_volume", authorized_clients=["52:54:00:12:34:56"]))
        self.assertEqual(job.transport, "unicast")
        with self.assertRaisesRegex(JobValidationError, "restore jobs only"):
            DeploymentJob.from_dict(valid_job(operation="save", target_type="logical_volume", transport="multicast", multicast_group="239.192.12.20", multicast_port=12000, authorized_clients=["52:54:00:12:34:56"]))

    def test_remote_clone_accepts_partition_target_only(self):
        payload = valid_job(
            operation="clone", image_id=None, source_device="/dev/nvme0n1p2",
            target_type="partition", transport="unicast",
            authorized_clients=["52:54:00:12:34:56"],
        )
        job = DeploymentJob.from_dict(payload)
        self.assertEqual(job.target_type, "partition")
        self.assertEqual(DeploymentJob.from_json(job.to_json()).target_type, "partition")

    def test_logical_volume_is_supported_for_save_and_restore_but_not_clone(self):
        for operation in ("save", "restore"):
            options = {"authorized_clients": ["52:54:00:12:34:56"]} if operation == "save" else {}
            job = DeploymentJob.from_dict(valid_job(operation=operation, target_type="logical_volume", **options))
            self.assertEqual(job.target_type, "logical_volume")
            self.assertEqual(DeploymentJob.from_json(job.to_json()).target_type, "logical_volume")
        payload = valid_job(operation="clone", target_type="logical_volume")
        payload["image_id"] = None
        payload["source_device"] = "/dev/sda"
        with self.assertRaisesRegex(JobValidationError, "only for save or restore"):
            DeploymentJob.from_dict(payload)

    def test_clone_job_requires_local_source_device_and_has_no_image(self):
        payload = valid_job(
            operation="clone", image_id=None, source_device="/dev/nvme0n1",
            transport="unicast",
        )
        job = DeploymentJob.from_dict(payload)
        self.assertEqual(job.operation, "clone")
        self.assertIsNone(job.image_id)
        self.assertEqual(job.source_device, "/dev/nvme0n1")
        self.assertEqual(DeploymentJob.from_json(job.to_json()), job)
        for invalid_source in ("../sda", "/dev/", "/dev/sda\\n"):
            with self.subTest(source_device=invalid_source):
                with self.assertRaisesRegex(JobValidationError, "source_device"):
                    DeploymentJob.from_dict(valid_job(
                        operation="clone", image_id=None, source_device=invalid_source,
                    ))
        with self.assertRaisesRegex(JobValidationError, "image_id"):
            DeploymentJob.from_dict(valid_job(
                operation="clone", image_id="unexpected-image", source_device="/dev/sda",
            ))
        physical = DeploymentJob.from_dict(valid_job(
            operation="clone", image_id=None, source_device="/dev/sda",
            target_type="disk", transport="unicast",
        ))
        self.assertEqual(physical.transport, "unicast")
        self.assertEqual(DeploymentJob.from_json(physical.to_json()), physical)
        partition_clone = DeploymentJob.from_dict(valid_job(
            operation="clone", image_id=None, source_device="/dev/sda",
            target_type="partition", transport="unicast",
        ))
        self.assertEqual(partition_clone.target_type, "partition")

    def test_rejects_removed_multicast_metadata_fields(self):
        for field in ("source_identity", "staging_required_bytes"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(JobValidationError, "Unknown job fields"):
                    DeploymentJob.from_dict(valid_job(**{field: {}}))

    def test_restore_job_can_reference_a_simple_remote_repository_id(self):
        job = DeploymentJob.from_dict(valid_job(repository_id="nas-images"))
        self.assertEqual(job.repository_id, "nas-images")
        self.assertEqual(DeploymentJob.from_json(job.to_json()), job)
        self.assertEqual(job.to_dict()["repository_id"], "nas-images")

    def test_per_client_stable_target_bindings_round_trip_and_match(self):
        payload = valid_job(
            authorized_clients=["52:54:00:12:34:56"],
            target_bindings={
                "52:54:00:12:34:56": {"wwn": "0x5000CCA123456789", "serial": "DISK-001"},
            },
        )
        job = DeploymentJob.from_dict(payload)
        self.assertEqual(
            DeploymentJob.from_json(job.to_json()).target_bindings,
            (("52:54:00:12:34:56", "0x5000CCA123456789", "DISK-001", None),),
        )
        self.assertTrue(job.authorizes_target("52:54:00:12:34:56", {
            "wwn": "0x5000cca123456789", "serial": "DISK-001",
        }))
        self.assertFalse(job.authorizes_target("52:54:00:12:34:56", {
            "wwn": "0x5000cca123456789", "serial": "DISK-002",
        }))
        self.assertFalse(job.authorizes_target("52:54:00:12:34:56", {
            "wwn": "0x5000cca123456789",
        }))
        self.assertFalse(job.authorizes_target("52:54:00:12:34:57", {
            "wwn": "0x5000cca123456789", "serial": "DISK-001",
        }))

    def test_stable_target_bindings_must_cover_every_selected_client(self):
        with self.assertRaisesRegex(JobValidationError, "every selected Client"):
            DeploymentJob.from_dict(valid_job(target_bindings={
                "52:54:00:12:34:56": {"wwn": "wwn-1", "serial": None},
            }))

    def test_partition_target_binding_requires_parent_identity_and_partuuid(self):
        job = DeploymentJob.from_dict(valid_job(
            authorized_clients=["52:54:00:12:34:56"],
            target_type="partition",
            target_bindings={"52:54:00:12:34:56": {
                "wwn": "wwn-1", "serial": None, "partuuid": "PART-UUID-1",
            }},
        ))
        self.assertTrue(job.authorizes_target("52:54:00:12:34:56", {
            "wwn": "wwn-1", "serial": None, "partuuid": "part-uuid-1",
        }))
        self.assertFalse(job.authorizes_target("52:54:00:12:34:56", {
            "wwn": "wwn-1", "serial": None, "partuuid": "PART-UUID-2",
        }))
        with self.assertRaisesRegex(JobValidationError, "PARTUUID"):
            DeploymentJob.from_dict(valid_job(
                authorized_clients=["52:54:00:12:34:56"], target_type="partition",
                target_bindings={"52:54:00:12:34:56": {"wwn": "wwn-1", "serial": None}},
            ))

    def test_unbound_client_retains_interactive_target_approval(self):
        job = DeploymentJob.from_dict(valid_job())
        self.assertTrue(job.authorizes_target("52:54:00:12:34:56", {"path": "/dev/sda"}))

    def test_target_bindings_reject_unknown_clients_and_weak_selectors(self):
        invalid = [
            {"ff:54:00:12:34:56": {"wwn": "x", "serial": None}},
            {"52:54:00:12:34:99": {"wwn": "x", "serial": None}},
            {"52:54:00:12:34:56": {"wwn": None, "serial": None}},
            {"52:54:00:12:34:56": {"wwn": "", "serial": None}},
            {"52:54:00:12:34:56": {"wwn": "../device", "serial": None, "path": "/dev/sda"}},
            {"52:54:00:12:34:56": {"wwn": None, "serial": "bad" + chr(10) + "serial"}},
        ]
        for bindings in invalid:
            with self.subTest(bindings=bindings):
                with self.assertRaises(JobValidationError):
                    DeploymentJob.from_dict(valid_job(target_bindings=bindings))

    def test_http_restore_source_is_coordinator_side_and_exclusive_with_repository(self):
        url = "https://images.example.test/disk.manifest.json"
        job = DeploymentJob.from_dict(valid_job(image_url=url))
        self.assertEqual(job.image_url, url)
        self.assertEqual(job.to_dict()["image_url"], url)
        with self.assertRaisesRegex(JobValidationError, "cannot be combined"):
            DeploymentJob.from_dict(valid_job(image_url=url, repository_id="nas-images"))
        with self.assertRaises(JobValidationError):
            DeploymentJob.from_dict(valid_job(image_url="file:///etc/passwd"))
        with self.assertRaises(JobValidationError):
            DeploymentJob.from_dict(valid_job(image_url=url + "?token=secret"))
        with self.assertRaises(JobValidationError):
            DeploymentJob.from_dict(valid_job(operation="save", image_url=url))

    def test_repository_id_is_allowed_for_capture_and_restore_but_not_clone(self):
        capture = DeploymentJob.from_dict(valid_job(operation="save", repository_id="s3-archive", authorized_clients=["52:54:00:12:34:56"]))
        self.assertEqual(capture.repository_id, "s3-archive")
        restore = DeploymentJob.from_dict(valid_job(repository_id="nas-images"))
        self.assertEqual(restore.repository_id, "nas-images")
        with self.assertRaisesRegex(JobValidationError, "only for save or restore"):
            DeploymentJob.from_dict(valid_job(
                operation="clone", image_id=None, source_device="/dev/sda",
                repository_id="s3-archive",
            ))
        for invalid in ("../images", "", "UpperCase"):
            with self.subTest(repository_id=invalid):
                with self.assertRaisesRegex(JobValidationError, "repository_id"):
                    DeploymentJob.from_dict(valid_job(repository_id=invalid))

    def test_non_clone_jobs_reject_source_device(self):
        with self.assertRaisesRegex(JobValidationError, "only valid for clone"):
            DeploymentJob.from_dict(valid_job(source_device="/dev/sda"))

    def test_rejects_unknown_fields(self):
        with self.assertRaisesRegex(JobValidationError, "Unknown"):
            DeploymentJob.from_dict(valid_job(shell_command="dd if=/dev/zero"))

    def test_rejects_invalid_job_id_and_image_path(self):
        with self.assertRaisesRegex(JobValidationError, "UUID"):
            DeploymentJob.from_dict(valid_job(job_id="not-a-uuid"))
        with self.assertRaisesRegex(JobValidationError, "simple identifier"):
            DeploymentJob.from_dict(valid_job(image_id="../etc/passwd"))

    def test_rejects_empty_or_duplicate_client_allowlist(self):
        with self.assertRaisesRegex(JobValidationError, "non-empty"):
            DeploymentJob.from_dict(valid_job(authorized_clients=[]))
        with self.assertRaisesRegex(JobValidationError, "Duplicate"):
            DeploymentJob.from_dict(valid_job(authorized_clients=[
                "52:54:00:12:34:56", "52:54:00:12:34:56"
            ]))

    def test_rejects_non_unicast_client_mac(self):
        with self.assertRaisesRegex(JobValidationError, "unicast"):
            DeploymentJob.from_dict(valid_job(authorized_clients=["ff:ff:ff:ff:ff:ff"]))
        with self.assertRaisesRegex(JobValidationError, "unicast"):
            DeploymentJob.from_dict(valid_job(authorized_clients=["00:00:00:00:00:00"]))

    def test_rejects_wrong_json_field_types(self):
        with self.assertRaisesRegex(JobValidationError, "schema_version"):
            DeploymentJob.from_dict(valid_job(schema_version=True))
        with self.assertRaisesRegex(JobValidationError, "operation"):
            DeploymentJob.from_dict(valid_job(operation=[]))
        with self.assertRaisesRegex(JobValidationError, "transport must"):
            DeploymentJob.from_dict(valid_job(transport="broadcast"))

    def test_rejects_multicast_without_group_and_port(self):
        with self.assertRaisesRegex(JobValidationError, "multicast_group"):
            DeploymentJob.from_dict(valid_job(transport="multicast"))

    def test_rejects_multicast_fields(self):
        with self.assertRaisesRegex(JobValidationError, "only valid for multicast transport"):
            DeploymentJob.from_dict(valid_job(multicast_group="239.10.10.10"))

    def test_rejects_invalid_interface_name(self):
        with self.assertRaisesRegex(JobValidationError, "interface"):
            DeploymentJob.from_dict(valid_job(network_interface="../../tmp/x"))

    def test_start_policies_are_mutually_exclusive(self):
        self.assertEqual(
            DeploymentJob.from_dict(valid_job(
                start_policy="expected_clients", expected_clients=2
            )).expected_clients,
            2,
        )
        self.assertTrue(DeploymentJob.from_dict(valid_job(
            start_policy="deadline", start_deadline="2030-01-01T12:00:00Z"
        )).start_deadline.endswith("Z"))
        with self.assertRaisesRegex(JobValidationError, "expected_clients"):
            DeploymentJob.from_dict(valid_job(
                start_policy="expected_clients", expected_clients=3
            ))
        with self.assertRaisesRegex(JobValidationError, "UTC"):
            DeploymentJob.from_dict(valid_job(
                start_policy="deadline", start_deadline="2030-01-01T12:00:00"
            ))

    def test_post_action_defaults_to_none_and_round_trips(self):
        default_job = DeploymentJob.from_dict(valid_job())
        self.assertEqual(default_job.post_action, "none")
        reboot_job = DeploymentJob.from_dict(valid_job(post_action="reboot"))
        self.assertEqual(DeploymentJob.from_json(reboot_job.to_json()).post_action, "reboot")
        poweroff_job = DeploymentJob.from_dict(valid_job(post_action="poweroff"))
        self.assertEqual(DeploymentJob.from_json(poweroff_job.to_json()).post_action, "poweroff")

    def test_post_action_rejects_save_and_unknown_values(self):
        with self.assertRaisesRegex(JobValidationError, "only for restore and clone"):
            DeploymentJob.from_dict(valid_job(operation="save", post_action="reboot", authorized_clients=["52:54:00:12:34:56"]))
        with self.assertRaisesRegex(JobValidationError, "post_action"):
            DeploymentJob.from_dict(valid_job(post_action="shell"))

    def test_from_json_rejects_duplicate_fields_at_every_level(self):
        duplicate_top_level = (
            '{"schema_version":1,"schema_version":1}'
        )
        duplicate_nested = (
            '{"schema_version":1,"target_bindings":'
            '{"52:54:00:12:34:56":{"wwn":"first","wwn":"second"}}}'
        )
        for document in (duplicate_top_level, duplicate_nested):
            with self.subTest(document=document):
                with self.assertRaisesRegex(JobValidationError, "Duplicate job field"):
                    DeploymentJob.from_json(document)

    def test_from_json_rejects_non_finite_and_overflowing_numbers(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e999"):
            document = json.dumps(valid_job()).replace('"schema_version": 2', f'"schema_version": {number}')
            with self.subTest(number=number), self.assertRaisesRegex(JobValidationError, "non-finite JSON number"):
                DeploymentJob.from_json(document)

    def test_rejects_invalid_json_and_unsupported_schema(self):
        with self.assertRaisesRegex(JobValidationError, "valid JSON"):
            DeploymentJob.from_json("{")
        with self.assertRaisesRegex(JobValidationError, "schema_version"):
            DeploymentJob.from_dict(valid_job(schema_version=1))

    def test_multicast_restore_accepts_scoped_group_and_even_udpcast_port(self):
        job = DeploymentJob.from_dict(valid_job(
            transport="multicast", multicast_group="239.192.12.20",
            multicast_port=12000,
        ))
        self.assertEqual(job.transport, "multicast")
        self.assertEqual(job.multicast_group, "239.192.12.20")
        self.assertEqual(job.multicast_port, 12000)
        self.assertEqual(DeploymentJob.from_json(job.to_json()).to_dict(), job.to_dict())

    def test_multicast_is_restore_only_and_requires_valid_network_parameters(self):
        with self.assertRaisesRegex(JobValidationError, "restore jobs only"):
            DeploymentJob.from_dict(valid_job(
                operation="clone", image_id=None, source_device="/dev/sda",
                transport="multicast", multicast_group="239.192.12.20",
                multicast_port=12000,
            ))
        for group, port in (("224.0.0.1", 12000), ("239.192.12.20", 12001), ("239.192.12.20", 70000)):
            with self.subTest(group=group, port=port), self.assertRaises(JobValidationError):
                DeploymentJob.from_dict(valid_job(
                    transport="multicast", multicast_group=group,
                    multicast_port=port,
                ))

    def test_coordinator_endpoint_is_validated_and_round_trips(self):
        job = DeploymentJob.from_dict(valid_job(
            coordinator_address="192.0.2.10", coordinator_port=9555,
        ))
        restored = DeploymentJob.from_json(job.to_json())
        self.assertEqual(restored.coordinator_address, "192.0.2.10")
        self.assertEqual(restored.coordinator_port, 9555)
        self.assertEqual(restored.to_dict()["coordinator_port"], 9555)

    def test_coordinator_endpoint_rejects_partial_or_unusable_values(self):
        invalid = (
            {"coordinator_address": "192.0.2.10"},
            {"coordinator_port": 9555},
            {"coordinator_address": "0.0.0.0", "coordinator_port": 9555},
            {"coordinator_address": "127.0.0.1", "coordinator_port": 9555},
            {"coordinator_address": "239.1.1.1", "coordinator_port": 9555},
            {"coordinator_address": "192.0.2.10", "coordinator_port": True},
            {"coordinator_address": "192.0.2.10", "coordinator_port": 80},
        )
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(JobValidationError):
                DeploymentJob.from_dict(valid_job(**fields))


if __name__ == "__main__":
    unittest.main()
