import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "build" / "generate-shared-answer.py"
SPEC = importlib.util.spec_from_file_location("feclora_shared_answer_generator", SCRIPT)
GENERATOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GENERATOR)


CLIENTS = [
    "02:00:00:00:00:01=naa.0001|disk-1",
    "02:00:00:00:00:02=|disk-2",
]


class SharedAnswerGeneratorTests(unittest.TestCase):
    def test_generates_partition_restore_with_parent_disk_and_partuuid(self):
        answer = json.loads(GENERATOR.build_shared_answer(
            image_id="partition-image", repository_id="primary",
            clients=[
                "02:00:00:00:00:01=naa.parent-1|serial-1|part-uuid-1",
            ],
            network_interface="enp2s0",
            target_type="partition",
        ))
        self.assertEqual(answer["target_type"], "partition")
        self.assertEqual(answer["target_bindings"]["02:00:00:00:00:01"]["partuuid"], "part-uuid-1")

    def test_pxe_uses_dynamic_admission_and_no_per_client_target_map(self):
        answer = json.loads(GENERATOR.build_shared_answer(
            image_id="fleet-image", repository_id="primary",
            boot_method="pxe", max_clients=24, max_duration_seconds=900,
            source_size_bytes=1000000, logical_sector_size=512,
        ))
        self.assertEqual(answer["network_interface"], "auto")
        self.assertEqual(answer["boot_method"], "pxe")
        self.assertEqual(answer["authorized_clients"], [])
        self.assertNotIn("target_bindings", answer)
        self.assertEqual(answer["admission_mode"], "unattended")
        self.assertEqual(answer["max_clients"], 24)
        self.assertEqual(answer["max_duration_seconds"], 900)
        self.assertEqual(answer["source_size_bytes"], 1000000)
        self.assertEqual(answer["logical_sector_size"], 512)

    def test_pxe_rejects_client_allowlists(self):
        with self.assertRaisesRegex(GENERATOR.AnswerGenerationError, "do not accept"):
            GENERATOR.build_shared_answer(
                image_id="fleet-image", repository_id="primary",
                clients=CLIENTS, boot_method="pxe", max_clients=24,
                source_size_bytes=1000000, logical_sector_size=512,
            )

    def test_generates_multicast_answer_without_operator_group_or_port(self):
        answer = json.loads(GENERATOR.build_shared_answer(
            image_id="fleet-image", repository_id="primary",
            clients=CLIENTS, network_interface="enp2s0",
            transport="multicast",
        ))
        self.assertEqual(answer["transport"], "multicast")
        self.assertTrue(answer["multicast_group"].startswith("239."))
        self.assertEqual(answer["multicast_port"] % 2, 0)
        self.assertGreaterEqual(answer["multicast_port"], 1024)

    def test_output_is_private_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "answer.json"
            document = GENERATOR.build_shared_answer(
                image_id="fleet-image", repository_id="primary",
                clients=CLIENTS, network_interface="enp2s0",
            )
            GENERATOR.write_shared_answer(document, str(output))
            self.assertEqual(len(json.loads(document)["authorized_clients"]), 2)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with self.assertRaisesRegex(GENERATOR.AnswerGenerationError, "already exists"):
                GENERATOR.write_shared_answer("replacement", str(output))
            self.assertEqual(output.read_text(), document)


if __name__ == "__main__":
    unittest.main()
