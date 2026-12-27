from __future__ import annotations

import json
import unittest

from feclora.network.pxe_answer import (
    PXEAnswerError, parse_pxe_answer, validate_pxe_answer,
)


class PXEAnswerTests(unittest.TestCase):
    def valid_answer(self):
        return {
            "schema_version": 1, "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
            "operation": "restore", "image_id": "fedora-workstation",
            "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "start_policy": "automatic", "expected_clients": None,
            "start_deadline": None, "repository_id": "nas-images",
            "confirm_destructive": True,
            "coordinator_address": "192.0.2.10", "coordinator_port": 9555,
            "target_bindings": {
                "52:54:00:12:34:56": {"wwn": "wwn-client-1", "serial": None},
            },
        }


    def test_accepts_iso_boot_shared_automatic_unicast_job(self):
        answer = {
            "schema_version": 1, "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
            "operation": "restore", "image_id": "fedora-workstation",
            "target_type": "disk",
            "authorized_clients": ["52:54:00:12:34:56"],
            "network_interface": "enp1s0", "transport": "unicast",
            "start_policy": "automatic", "expected_clients": None,
            "start_deadline": None, "repository_id": "nas-images",
            "confirm_destructive": True,
            "coordinator_address": "192.0.2.10", "coordinator_port": 9555,
            "target_bindings": {
                "52:54:00:12:34:56": {"wwn": "wwn-client-1", "serial": None},
            },
        }
        result = parse_pxe_answer(json.dumps(answer))
        self.assertEqual(result["start_policy"], "automatic")
        self.assertEqual(result["transport"], "unicast")
        self.assertNotIn("boot_method", result)

    def test_accepts_iso_boot_shared_automatic_multicast_restore_job(self):
        answer = self.valid_answer()
        second_mac = "52:54:00:12:34:57"
        answer["authorized_clients"].append(second_mac)
        answer["target_bindings"][second_mac] = {
            "wwn": "wwn-client-2", "serial": None,
        }
        answer["transport"] = "multicast"
        answer["multicast_group"] = "239.10.20.30"
        answer["multicast_port"] = 9000
        result = parse_pxe_answer(json.dumps(answer))
        self.assertEqual(result["transport"], "multicast")
        self.assertEqual(result["multicast_group"], "239.10.20.30")
        self.assertEqual(result["multicast_port"], 9000)

    def test_accepts_valid_answer(self):
        result = validate_pxe_answer(self.valid_answer())
        self.assertEqual(result["image_id"], "fedora-workstation")
        self.assertEqual(result["target_bindings"]["52:54:00:12:34:56"]["wwn"], "wwn-client-1")

    def test_rejects_retired_schema_v2_answer(self):
        answer = {
            "schema_version": 2, "operation": "restore",
            "image_id": "fedora-workstation", "repository_id": "nas-images",
            "target": {"wwn": "0x5000abcd1234", "serial": None},
            "confirm_destructive": True, "start": True,
        }
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_accepts_valid_repository_ids(self):
        for identifier in ("nas", "archive-01", "s3-images"):
            with self.subTest(identifier=identifier):
                answer = self.valid_answer()
                answer["repository_id"] = identifier
                validate_pxe_answer(answer)

    def test_rejects_invalid_repository_ids(self):
        for identifier in ("", "../nas", "NAS", "nas/images", "a" * 49):
            with self.subTest(identifier=identifier):
                answer = self.valid_answer()
                answer["repository_id"] = identifier
                with self.assertRaises(PXEAnswerError):
                    validate_pxe_answer(answer)

    def test_rejects_legacy_repository_url_field(self):
        answer = self.valid_answer()
        answer["repository_url"] = "nfs://images.example.net/export"
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_requires_stable_target_selector(self):
        answer = self.valid_answer()
        answer["target_bindings"] = {"52:54:00:12:34:56": {"wwn": None, "serial": None}}
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_requires_explicit_destructive_confirmation_and_start(self):
        invalid_answers = []
        answer = self.valid_answer()
        answer["confirm_destructive"] = False
        invalid_answers.append(answer)
        answer = self.valid_answer()
        answer["start_policy"] = "manual"
        invalid_answers.append(answer)
        for answer in invalid_answers:
            with self.subTest(answer=answer), self.assertRaises(PXEAnswerError):
                validate_pxe_answer(answer)

    def test_rejects_credential_reference(self):
        answer = self.valid_answer()
        answer["credential_ref"] = "archive"
        with self.assertRaisesRegex(PXEAnswerError, "Unknown job fields"):
            validate_pxe_answer(answer)

    def test_rejects_unknown_and_missing_fields(self):
        answer = self.valid_answer()
        answer["device_path"] = "/dev/sda"
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)
        answer = self.valid_answer()
        del answer["image_id"]
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_rejects_duplicate_json_fields(self):
        raw = json.dumps(self.valid_answer())
        raw = raw[:-1] + ',"schema_version":1}'
        with self.assertRaisesRegex(PXEAnswerError, "duplicate answer field: schema_version"):
            parse_pxe_answer(raw)

    def test_rejects_duplicate_nested_json_fields(self):
        raw = json.dumps(self.valid_answer())
        raw = raw.replace(
            '"wwn": "wwn-client-1", "serial": null',
            '"wwn": "wwn-client-1", "wwn": "wwn-client-2", "serial": null',
        )
        with self.assertRaisesRegex(PXEAnswerError, "duplicate answer field: wwn"):
            parse_pxe_answer(raw)

    def test_rejects_non_object_json_root(self):
        with self.assertRaisesRegex(PXEAnswerError, "JSON object"):
            parse_pxe_answer(b'["not", "an", "answer"]')

    def test_rejects_invalid_utf8_answer(self):
        with self.assertRaisesRegex(PXEAnswerError, "UTF-8 JSON"):
            parse_pxe_answer(b'{"schema_version":2}\xff')

    def test_rejects_invalid_json_and_oversized_document(self):
        with self.assertRaises(PXEAnswerError):
            parse_pxe_answer("{")
        with self.assertRaises(PXEAnswerError):
            parse_pxe_answer(b"x" * (64 * 1024 + 1))


if __name__ == "__main__":
    unittest.main()
