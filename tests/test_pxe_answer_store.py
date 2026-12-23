from __future__ import annotations

import json
import threading
import time
import os
import tempfile
import unittest
from unittest.mock import patch
import uuid
from pathlib import Path

from feclora.network.pxe_answer_store import (
    PXEAnswerStoreError, clear_stale_pxe_answers, publish_pxe_answer, revoke_pxe_answer,
)


class PXEAnswerStoreTests(unittest.TestCase):
    JOB_ID = "3b241101-e2bb-4255-8caf-4136c566a962"

    def answer(self):
        return json.dumps({
            "schema_version": 2, "operation": "restore",
            "image_id": "fedora", "repository_id": "nas-images",
            "target": {"wwn": "0x5000abcd", "serial": None},
            "confirm_destructive": True, "start": True,
        }).encode()

    def test_publishes_answer_atomically_and_revokes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            result = publish_pxe_answer(
                tmp, self.JOB_ID, self.answer(), address="192.0.2.10",
            )
            self.assertTrue(Path(result["directory"], "answer.json").is_file())
            self.assertEqual(Path(result["directory"], "answer.json").stat().st_mode & 0o777, 0o444)
            current = Path(tmp) / "unattended-answer.json"
            self.assertTrue(current.is_file())
            self.assertTrue(os.path.samefile(current, Path(result["directory"], "answer.json")))
            self.assertEqual(result["answer_url"], f"http://192.0.2.10:8080/answers/{self.JOB_ID}/answer.json")
            published_answer = json.loads(Path(result["directory"], "answer.json").read_text())
            self.assertNotIn("expires_at", published_answer)

            self.assertTrue(revoke_pxe_answer(tmp, self.JOB_ID))
            self.assertFalse(current.exists())
            self.assertFalse(revoke_pxe_answer(tmp, self.JOB_ID))

    def test_alias_publication_failure_rolls_back_job_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            with patch(
                "feclora.network.pxe_answer_store._set_current_answer_alias",
                side_effect=PXEAnswerStoreError("alias update failed"),
            ):
                with self.assertRaisesRegex(PXEAnswerStoreError, "alias update failed"):
                    publish_pxe_answer(
                        tmp, self.JOB_ID, self.answer(), address="192.0.2.10",
                    )
            self.assertFalse((Path(tmp) / "answers" / self.JOB_ID).exists())
            self.assertFalse((Path(tmp) / "unattended-answer.json").exists())

    def test_revoking_old_job_preserves_newer_current_answer_alias(self):
        newer_job = "f47ac10b-58cc-4372-a567-0e02b2c3d480"
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            old = publish_pxe_answer(
                tmp, self.JOB_ID, self.answer(), address="192.0.2.10",
            )
            current = publish_pxe_answer(
                tmp, newer_job, self.answer(), address="192.0.2.10",
            )
            alias = Path(tmp) / "unattended-answer.json"
            self.assertTrue(os.path.samefile(alias, Path(current["directory"]) / "answer.json"))
            self.assertTrue(revoke_pxe_answer(tmp, self.JOB_ID))
            self.assertTrue(alias.is_file())
            self.assertTrue(os.path.samefile(alias, Path(current["directory"]) / "answer.json"))
            self.assertFalse(Path(old["directory"]).exists())

    def test_revoke_cannot_remove_alias_republished_by_concurrent_job(self):
        newer_job = "f47ac10b-58cc-4372-a567-0e02b2c3d480"
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            old = publish_pxe_answer(
                tmp, self.JOB_ID, self.answer(), address="192.0.2.10",
            )
            alias = Path(tmp) / "unattended-answer.json"
            matched_old_alias = threading.Event()
            allow_revoke_to_continue = threading.Event()
            original_samefile = os.path.samefile
            errors = []
            published = {}

            def controlled_samefile(first, second):
                matches = original_samefile(first, second)
                if matches:
                    matched_old_alias.set()
                    if not allow_revoke_to_continue.wait(2):
                        raise RuntimeError("test timed out waiting to continue revocation")
                return matches

            def revoke_old():
                try:
                    revoke_pxe_answer(tmp, self.JOB_ID)
                except Exception as exc:
                    errors.append(exc)

            def publish_new():
                try:
                    published.update(publish_pxe_answer(
                        tmp, newer_job, self.answer(), address="192.0.2.10",
                    ))
                except Exception as exc:
                    errors.append(exc)

            with patch("feclora.network.pxe_answer_store.os.path.samefile", side_effect=controlled_samefile):
                revoker = threading.Thread(target=revoke_old)
                revoker.start()
                self.assertTrue(matched_old_alias.wait(2))
                publisher = threading.Thread(target=publish_new)
                publisher.start()
                time.sleep(0.05)
                self.assertTrue(alias.is_file())
                allow_revoke_to_continue.set()
                revoker.join(2)
                publisher.join(2)

            self.assertFalse(revoker.is_alive())
            self.assertFalse(publisher.is_alive())
            self.assertEqual(errors, [])
            self.assertFalse(Path(old["directory"]).exists())
            self.assertTrue(os.path.samefile(alias, Path(published["directory"]) / "answer.json"))

    def test_rejects_invalid_answer_and_noncanonical_job_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            with self.assertRaises(PXEAnswerStoreError):
                publish_pxe_answer(
                    tmp, self.JOB_ID, b"{}", address="192.0.2.10",
                )
            with self.assertRaises(PXEAnswerStoreError):
                publish_pxe_answer(
                    tmp, str(uuid.UUID(self.JOB_ID)).upper(), self.answer(),
                    address="192.0.2.10",
                )

    def test_clears_all_stale_job_answer_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            for job_id in (self.JOB_ID, "f47ac10b-58cc-4372-a567-0e02b2c3d480"):
                publish_pxe_answer(
                    tmp, job_id, self.answer(), address="192.0.2.10",
                )
            self.assertEqual(clear_stale_pxe_answers(tmp), 2)
            self.assertEqual(clear_stale_pxe_answers(tmp), 0)
            self.assertFalse((Path(tmp) / "answers" / self.JOB_ID).exists())
            self.assertFalse((Path(tmp) / "unattended-answer.json").exists())

    def test_refuses_to_replace_existing_job_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            args = (tmp, self.JOB_ID, self.answer())
            kwargs = {"address": "192.0.2.10"}
            publish_pxe_answer(*args, **kwargs)
            with self.assertRaisesRegex(PXEAnswerStoreError, "already published"):
                publish_pxe_answer(*args, **kwargs)

    def test_answer_store_lock_serializes_threads(self):
        from feclora.network.pxe_answer_store import _answer_store_lock

        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o755)
            entered = threading.Event()
            release = threading.Event()
            second_entered = threading.Event()

            def first():
                with _answer_store_lock(Path(tmp)):
                    entered.set()
                    self.assertTrue(release.wait(2))

            def second():
                self.assertTrue(entered.wait(2))
                with _answer_store_lock(Path(tmp)):
                    second_entered.set()

            a = threading.Thread(target=first)
            b = threading.Thread(target=second)
            a.start()
            b.start()
            self.assertTrue(entered.wait(2))
            time.sleep(0.05)
            self.assertFalse(second_entered.is_set())
            release.set()
            a.join(2)
            b.join(2)
            self.assertFalse(a.is_alive())
            self.assertFalse(b.is_alive())
            self.assertTrue(second_entered.is_set())

    def test_refuses_unsafe_http_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.chmod(tmp, 0o777)
            with self.assertRaises(PXEAnswerStoreError):
                publish_pxe_answer(
                    tmp, self.JOB_ID, self.answer(), address="192.0.2.10",
                )


if __name__ == "__main__":
    unittest.main()
