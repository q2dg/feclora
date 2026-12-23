from __future__ import annotations

import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from feclora.storage.capture_passphrase import (
    CapturePassphraseError, consume, provide,
)


class CapturePassphraseTests(unittest.TestCase):
    def test_passphrase_is_consumed_once_under_concurrent_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("feclora.storage.capture_passphrase.DIRECTORY", Path(directory)):
                operation_id = "00000000-0000-4000-8000-000000000123"
                provide(operation_id, "correct horse battery staple")
                barrier = threading.Barrier(3)
                results = []
                result_lock = threading.Lock()

                def worker():
                    barrier.wait()
                    try:
                        result = consume(operation_id, timeout=0.2, poll_interval=0.01)
                    except CapturePassphraseError:
                        result = None
                    with result_lock:
                        results.append(result)

                workers = [threading.Thread(target=worker) for _ in range(2)]
                for worker_thread in workers:
                    worker_thread.start()
                barrier.wait()
                for worker_thread in workers:
                    worker_thread.join(2)
                self.assertTrue(all(not worker_thread.is_alive() for worker_thread in workers))
                self.assertEqual(results.count("correct horse battery staple"), 1)
                self.assertEqual(results.count(None), 1)
                self.assertFalse((Path(directory) / operation_id).exists())


if __name__ == "__main__":
    unittest.main()
