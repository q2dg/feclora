from __future__ import annotations

import json
import unittest

from feclora.network.pxe_answer import (
    PXEAnswerError, parse_pxe_answer, validate_pxe_answer,
)


class PXEAnswerTests(unittest.TestCase):
    def valid_answer(self):
        return {
            "schema_version": 2, "job_id": "3b241101-e2bb-4255-8caf-4136c566a962",
            "operation": "restore", "image_id": "fedora-workstation",
            "target_type": "disk", "authorized_clients": [],
            "network_interface": "auto", "transport": "unicast",
            "start_policy": "automatic", "expected_clients": None,
            "start_deadline": None, "repository_id": "nas-images",
            "confirm_destructive": True, "boot_method": "pxe",
            "admission_mode": "unattended", "max_clients": 12,
            "max_duration_seconds": 300, "source_size_bytes": 1000000,
            "logical_sector_size": 512,
            "coordinator_address": "192.0.2.10", "coordinator_port": 9555,
        }

    def test_accepts_valid_dynamic_answer(self):
        result = validate_pxe_answer(self.valid_answer())
        self.assertEqual(result["image_id"], "fedora-workstation")
        self.assertEqual(result["authorized_clients"], [])
        self.assertEqual(result["admission_mode"], "unattended")
        self.assertEqual(result["max_clients"], 12)

    def test_accepts_multicast_dynamic_answer(self):
        answer = self.valid_answer()
        answer["transport"] = "multicast"
        answer["multicast_group"] = "239.10.20.30"
        answer["multicast_port"] = 9000
        result = parse_pxe_answer(json.dumps(answer))
        self.assertEqual(result["transport"], "multicast")
        self.assertEqual(result["multicast_group"], "239.10.20.30")
        self.assertEqual(result["multicast_port"], 9000)

    def test_rejects_non_pxe_answer(self):
        answer = self.valid_answer()
        answer["boot_method"] = "iso"
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_rejects_retired_answer_shape(self):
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

    def test_rejects_per_client_target_bindings(self):
        answer = self.valid_answer()
        answer["target_bindings"] = {}
        with self.assertRaises(PXEAnswerError):
            validate_pxe_answer(answer)

    def test_requires_explicit_destructive_confirmation_and_unattended_mode(self):
        invalid_answers = []
        answer = self.valid_answer()
        answer["confirm_destructive"] = False
        invalid_answers.append(answer)
        answer = self.valid_answer()
        answer["admission_mode"] = "interactive"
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

    def test_rejects_non_object_json_root(self):
        with self.assertRaisesRegex(PXEAnswerError, "JSON object"):
            parse_pxe_answer(b'["not", "an", "answer"]')

    def test_rejects_invalid_utf8_answer(self):
        with self.assertRaisesRegex(PXEAnswerError, "UTF-8 JSON"):
            parse_pxe_answer(b'{"schema_version":2}\\xff')

    def test_rejects_invalid_json_and_oversized_document(self):
        with self.assertRaises(PXEAnswerError):
            parse_pxe_answer("{")
        with self.assertRaises(PXEAnswerError):
            parse_pxe_answer(b"x" * (64 * 1024 + 1))


if __name__ == "__main__":
    unittest.main()
