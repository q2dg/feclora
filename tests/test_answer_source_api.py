from __future__ import annotations

import unittest
from unittest.mock import patch

from feclora.api import APIError, dispatch


class AnswerSourceAPITests(unittest.TestCase):
    def test_partition_listing_dispatches_without_parameters(self):
        with patch("feclora.storage.answer_source.list_answer_partitions",
                   return_value={"partitions": []}) as listing:
            self.assertEqual(dispatch({"action": "list_answer_partitions"}), {"partitions": []})
        listing.assert_called_once_with()

    def test_mount_dispatch_requires_only_device_path(self):
        with patch("feclora.storage.answer_source.mount_answer_partition",
                   return_value={"mount_token": "token"}) as mount:
            result = dispatch({
                "action": "mount_answer_partition",
                "params": {"device_path": "/dev/sdb1"},
            })
        self.assertEqual(result, {"mount_token": "token"})
        mount.assert_called_once_with("/dev/sdb1")
        with self.assertRaisesRegex(APIError, "exactly device_path"):
            dispatch({
                "action": "mount_answer_partition",
                "params": {"device_path": "/dev/sdb1", "extra": True},
            })

    def test_join_dispatch_passes_selected_file_and_mount_token(self):
        with patch("feclora.storage.answer_source.join_local_answer",
                   return_value={"started": True}) as join:
            result = dispatch({
                "action": "join_local_answer",
                "params": {"source_path": "/run/source/job.json", "mount_token": "token"},
            })
        self.assertEqual(result, {"started": True})
        join.assert_called_once_with("/run/source/job.json", "token")

    def test_unmount_dispatch_passes_only_mount_token(self):
        with patch("feclora.storage.answer_source.unmount_answer_partition",
                   return_value={"unmounted": False}) as unmount:
            result = dispatch({
                "action": "unmount_answer_partition",
                "params": {"mount_token": "token"},
            })
        self.assertEqual(result, {"unmounted": False})
        unmount.assert_called_once_with("token")


if __name__ == "__main__":
    unittest.main()
