from __future__ import annotations

import hashlib
import io
import tempfile
import unittest
from pathlib import Path

from feclora.storage.image_manifest import ImageArtifact, ImageManifest
from feclora.storage.s3_repository import (
    S3ObjectRepository, S3RepositoryConfig, S3RepositoryError,
)


class _NotFound(Exception):
    def __init__(self):
        self.response = {
            "Error": {"Code": "404"},
            "ResponseMetadata": {"HTTPStatusCode": 404},
        }


class _Paginator:
    def __init__(self, client):
        self.client = client

    def paginate(self, *, Bucket, Prefix):
        yield {"Contents": [
            {"Key": key} for key in sorted(self.client.objects)
            if key.startswith(Prefix)
        ]}


class _S3:
    def __init__(self):
        self.objects = {}
        self.uploads = {}
        self.events = []
        self.next_upload = 0

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise _NotFound()
        data, metadata = self.objects[Key]
        return {"ContentLength": len(data), "Metadata": metadata}

    def put_object(self, *, Bucket, Key, Body, IfNoneMatch=None, Metadata=None,
                   ContentLength=None, ContentType=None):
        if IfNoneMatch == "*" and Key in self.objects:
            raise RuntimeError("PreconditionFailed")
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[Key] = (data, Metadata or {})
        self.events.append(("put", Key))
        return {}

    def get_object(self, *, Bucket, Key):
        data, _metadata = self.objects[Key]
        return {"Body": io.BytesIO(data)}

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return _Paginator(self)

    def create_multipart_upload(self, *, Bucket, Key, Metadata):
        self.next_upload += 1
        upload_id = str(self.next_upload)
        self.uploads[upload_id] = {"key": Key, "metadata": Metadata, "parts": {}}
        return {"UploadId": upload_id}

    def upload_part(self, *, Bucket, Key, UploadId, PartNumber, Body):
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.uploads[UploadId]["parts"][PartNumber] = data
        return {"ETag": f'"{PartNumber}"'}

    def complete_multipart_upload(self, *, Bucket, Key, UploadId, MultipartUpload, IfNoneMatch):
        if IfNoneMatch == "*" and Key in self.objects:
            raise RuntimeError("PreconditionFailed")
        upload = self.uploads.pop(UploadId)
        data = b"".join(upload["parts"][number] for number in sorted(upload["parts"]))
        self.objects[Key] = (data, upload["metadata"])
        self.events.append(("complete", Key))
        return {}

    def abort_multipart_upload(self, *, Bucket, Key, UploadId):
        self.uploads.pop(UploadId, None)


def _config(**changes):
    values = {
        "endpoint_url": "https://objects.example.test",
        "region": "auto",
        "bucket": "feclora-images",
        "prefix": "server-a/images",
        "access_key_id": "0123456789ABCDEFGHIJ",
        "secret_access_key": "test-secret-key-value",
        "read_only": False,
    }
    values.update(changes)
    return S3RepositoryConfig(**values)


class S3RepositoryTests(unittest.TestCase):
    def test_download_small_object_enforces_size_and_closes_body(self):
        client = _S3()
        client.objects["server-a/images/answers/restore.json"] = (
            b'{"schema_version":2}', {},
        )
        repository = S3ObjectRepository(_config(), client=client)
        result = repository.download_small_object("answers/restore.json", max_bytes=64)
        self.assertEqual(result, b'{"schema_version":2}')
        with self.assertRaisesRegex(S3RepositoryError, "between 1 byte"):
            repository.download_small_object("answers/restore.json", max_bytes=4)
        with self.assertRaises(S3RepositoryError):
            repository.download_small_object("../secret.json", max_bytes=64)

    def test_bounded_control_document_reader_handles_short_stream_reads(self):
        class ShortReadBody(io.BytesIO):
            def read(self, size=-1):
                return super().read(3 if size < 0 else min(size, 3))

        class ShortReadS3(_S3):
            def get_object(self, *, Bucket, Key):
                data, _metadata = self.objects[Key]
                return {"Body": ShortReadBody(data)}

        payload = b'{"schema_version":2,"restore_id":"short-read"}'
        client = ShortReadS3()
        client.objects["server-a/images/answers/restore.json"] = (payload, {})
        repository = S3ObjectRepository(_config(), client=client)
        self.assertEqual(
            repository.download_small_object("answers/restore.json", max_bytes=128),
            payload,
        )
        with self.assertRaisesRegex(S3RepositoryError, "between 1 byte"):
            repository.download_small_object("answers/restore.json", max_bytes=8)

    def test_config_requires_https_endpoint_and_safe_prefix(self):
        with self.assertRaises(S3RepositoryError):
            _config(endpoint_url="http://objects.example.test")
        with self.assertRaises(S3RepositoryError):
            _config(prefix="../other-bucket")
        with self.assertRaises(S3RepositoryError):
            _config(endpoint_url="https://objects.example.test:65536")
        with self.assertRaises(S3RepositoryError):
            _config(endpoint_url="https://[malformed")

    def test_upload_publishes_manifest_after_verified_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"test image payload"
            (root / "lv-one.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="lv-one.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="lv-one", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "lv-one.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            result = repository.upload_image_set(root, "lv-one")
            self.assertTrue(result["committed"])
            self.assertEqual(
                [event[1] for event in client.events],
                ["server-a/images/lv-one/lv-one.raw", "server-a/images/lv-one.manifest.json"],
            )
            self.assertEqual(len(repository.list_images()), 1)

            destination = root / "restore"
            downloaded_manifest = repository.download_image_set("lv-one", destination)
            self.assertEqual(downloaded_manifest.name, "lv-one.manifest.json")
            self.assertEqual((destination / "lv-one.raw").read_bytes(), payload)

    def test_upload_commits_the_exact_manifest_snapshot_that_was_validated(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"snapshot-bound image payload"
            (root / "image.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="image.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="snapshot", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            manifest_path = root / "snapshot.manifest.json"
            original_manifest = manifest.to_json().encode("utf-8")
            manifest_path.write_bytes(original_manifest)
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            original_put = repository._put_file

            def mutate_manifest_after_payload_upload(*args):
                original_put(*args)
                manifest_path.write_text("{}", encoding="utf-8")

            repository._put_file = mutate_manifest_after_payload_upload
            repository.upload_image_set(root, "snapshot")
            self.assertEqual(
                client.objects["server-a/images/snapshot.manifest.json"][0],
                original_manifest,
            )

    def test_s3_upload_and_digest_do_not_follow_local_artifact_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "sensitive"
            target.write_bytes(b"not an image")
            link = root / "image.raw"
            link.symlink_to(target)
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            with self.assertRaises(S3RepositoryError):
                repository._digest(link)
            with self.assertRaises(S3RepositoryError):
                repository._put_file(
                    link, "server-a/images/link/image.raw",
                    hashlib.sha256(target.read_bytes()).hexdigest(),
                    target.stat().st_size,
                )
            self.assertEqual(client.objects, {})

    def test_concurrent_download_publication_accepts_only_identical_existing_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            temporary_file = root / ".artifact.part"
            destination = root / "artifact.raw"
            payload = b"same bytes"
            temporary_file.write_bytes(payload)
            destination.write_bytes(payload)
            S3ObjectRepository._link_verified_file(
                temporary_file, destination, expected_size=len(payload),
                expected_sha256=hashlib.sha256(payload).hexdigest(),
                description="artifact",
            )
            destination.write_bytes(b"different")
            with self.assertRaisesRegex(S3RepositoryError, "concurrently created with different content"):
                S3ObjectRepository._link_verified_file(
                    temporary_file, destination, expected_size=len(payload),
                    expected_sha256=hashlib.sha256(payload).hexdigest(),
                    description="artifact",
                )

    def test_concurrent_sidecar_publication_accepts_only_identical_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            temporary_file = root / ".metadata.part"
            destination = root / "image.p2v.json"
            expected = b'{"image_id":"image"}'
            temporary_file.write_bytes(expected)
            destination.write_bytes(expected)
            S3ObjectRepository._link_verified_bytes(
                temporary_file, destination, expected,
                max_bytes=1024, description="local P2V sidecar",
            )
            destination.write_bytes(b'{"image_id":"other"}')
            with self.assertRaisesRegex(S3RepositoryError, "concurrently created with different content"):
                S3ObjectRepository._link_verified_bytes(
                    temporary_file, destination, expected,
                    max_bytes=1024, description="local P2V sidecar",
                )

    def test_s3_download_refuses_insecure_existing_directory_without_chmod(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "shared"
            destination.mkdir()
            destination.chmod(0o755)
            repository = S3ObjectRepository(_config(), client=_S3())
            with self.assertRaisesRegex(S3RepositoryError, "must be a real directory"):
                repository.download_image_set("valid-image", destination)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o755)
            with self.assertRaisesRegex(S3RepositoryError, "must be a real directory"):
                repository.download_p2v("valid-image", destination)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o755)

    def test_s3_image_operations_reject_invalid_image_id_before_touching_destination(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "existing"
            destination.mkdir()
            destination.chmod(0o755)
            repository = S3ObjectRepository(_config(), client=_S3())
            with self.assertRaisesRegex(S3RepositoryError, "image identifier is invalid"):
                repository.download_image_set("../escape", destination)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o755)
            with self.assertRaisesRegex(S3RepositoryError, "image identifier is invalid"):
                repository.upload_image_set(root, "../escape")

    def test_bounded_local_metadata_reader_rejects_oversized_files_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            oversized = root / "oversized.json"
            oversized.write_bytes(b"x" * 17)
            with self.assertRaisesRegex(S3RepositoryError, "bounded regular file"):
                S3ObjectRepository._read_regular_file_bounded(
                    oversized, 16, "test metadata",
                )
            target = root / "target.json"
            target.write_bytes(b"{}")
            link = root / "link.json"
            link.symlink_to(target)
            with self.assertRaises(S3RepositoryError):
                S3ObjectRepository._read_regular_file_bounded(
                    link, 16, "test metadata",
                )

    def test_upload_rejects_existing_object_with_forged_matching_sha256_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"expected image payload"
            (root / "image.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="image.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="forged", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "forged.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = _S3()
            object_key = "server-a/images/forged/image.raw"
            # The object metadata claims the expected digest, but its body is
            # corrupt. Metadata alone must never authorize manifest commit.
            client.objects[object_key] = (
                b"x" * len(payload), {"sha256": artifact.sha256},
            )
            repository = S3ObjectRepository(_config(), client=client)

            with self.assertRaisesRegex(S3RepositoryError, "failed size or SHA-256 verification"):
                repository.upload_image_set(root, "forged")

            self.assertNotIn("server-a/images/forged.manifest.json", client.objects)

    def test_download_rejects_existing_manifest_with_same_id_but_different_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"committed remote payload"
            artifact = ImageArtifact(
                filename="image.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            remote = ImageManifest(
                image_id="collision", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            client.objects["server-a/images/collision/image.raw"] = (payload, {
                "sha256": artifact.sha256,
            })
            client.objects["server-a/images/collision.manifest.json"] = (
                remote.to_json().encode("utf-8"), {},
            )
            destination = root / "download"
            destination.mkdir(mode=0o700)
            destination.chmod(0o700)
            # Same image_id, but different content metadata. The previous
            # implementation accepted this and returned the stale manifest.
            stale = ImageManifest(
                image_id="collision", image_type="partition",
                source_size_bytes=len(payload) + 512, logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (destination / "collision.manifest.json").write_text(
                stale.to_json(), encoding="utf-8",
            )
            with self.assertRaisesRegex(S3RepositoryError, "different image metadata"):
                repository.download_image_set("collision", destination)

    def test_download_stops_when_remote_artifact_exceeds_manifest_size(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"small-image"
            (root / "image.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="image.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="bounded", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "bounded.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            repository.upload_image_set(root, "bounded")
            key = "server-a/images/bounded/image.raw"
            client.objects[key] = (b"x" * (len(payload) + 1024 * 1024), {})
            destination = root / "download"
            with self.assertRaisesRegex(S3RepositoryError, "exceeds its manifest size"):
                repository.download_image_set("bounded", destination)
            self.assertFalse((destination / "image.raw").exists())
            self.assertFalse(list(destination.glob("*.part")))

    def test_manifest_commit_failure_leaves_payload_invisible_to_inventory(self):
        class FailingManifestCommitS3(_S3):
            def put_object(self, *, Bucket, Key, Body, IfNoneMatch=None, Metadata=None,
                           ContentLength=None, ContentType=None):
                if Key.endswith(".manifest.json"):
                    raise RuntimeError("simulated manifest commit outage")
                return super().put_object(
                    Bucket=Bucket, Key=Key, Body=Body, IfNoneMatch=IfNoneMatch,
                    Metadata=Metadata, ContentLength=ContentLength, ContentType=ContentType,
                )

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"verified payload before manifest commit"
            (root / "lv-one.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="lv-one.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="lv-one", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "lv-one.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = FailingManifestCommitS3()
            repository = S3ObjectRepository(_config(), client=client)

            with self.assertRaisesRegex(S3RepositoryError, "manifest commit failed"):
                repository.upload_image_set(root, "lv-one")

            payload_key = "server-a/images/lv-one/lv-one.raw"
            manifest_key = "server-a/images/lv-one.manifest.json"
            self.assertIn(payload_key, client.objects)
            self.assertNotIn(manifest_key, client.objects)
            self.assertEqual(repository.list_images(), [])

    def test_upload_recovers_when_manifest_commit_succeeds_but_response_is_lost(self):
        class LostManifestResponseS3(_S3):
            def put_object(self, *, Bucket, Key, Body, IfNoneMatch=None, Metadata=None,
                           ContentLength=None, ContentType=None):
                result = super().put_object(
                    Bucket=Bucket, Key=Key, Body=Body, IfNoneMatch=IfNoneMatch,
                    Metadata=Metadata, ContentLength=ContentLength, ContentType=ContentType,
                )
                if Key.endswith(".manifest.json"):
                    raise TimeoutError("response lost after server commit")
                return result

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"manifest response lost after successful commit"
            (root / "image.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="image.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="lost-response", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "lost-response.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = LostManifestResponseS3()
            repository = S3ObjectRepository(_config(), client=client)
            result = repository.upload_image_set(root, "lost-response")
            self.assertTrue(result["committed"])
            self.assertEqual([item["image_id"] for item in repository.list_images()], ["lost-response"])

    def test_inventory_rejects_oversized_manifest_without_unbounded_read(self):
        client = _S3()
        client.objects["server-a/images/oversized.manifest.json"] = (
            b" " * (1024 * 1024 + 1), {},
        )
        repository = S3ObjectRepository(_config(), client=client)
        with self.assertRaisesRegex(S3RepositoryError, "exceeds the 1 MiB size limit"):
            repository.list_images()

    def test_inventory_ignores_noncanonical_nested_manifest_keys(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"image"
            (root / "lv-one.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="lv-one.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="lv-one", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "lv-one.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            repository.upload_image_set(root, "lv-one")
            manifest_key = "server-a/images/lv-one.manifest.json"
            data, metadata = client.objects.pop(manifest_key)
            client.objects["server-a/images/nested/lv-one.manifest.json"] = (data, metadata)
            self.assertEqual(repository.list_images(), [])

    def test_upload_refuses_existing_manifest_and_read_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = b"image"
            (root / "lv-one.raw").write_bytes(payload)
            artifact = ImageArtifact(
                filename="lv-one.raw", role="partition-image", format="raw",
                compression="none", size_bytes=len(payload), partition_id="p1",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            manifest = ImageManifest(
                image_id="lv-one", image_type="partition",
                source_size_bytes=len(payload), logical_sector_size=512,
                partition_table="none", artifacts=(artifact,),
            )
            (root / "lv-one.manifest.json").write_text(manifest.to_json(), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            repository.upload_image_set(root, "lv-one")
            with self.assertRaises(S3RepositoryError):
                repository.upload_image_set(root, "lv-one")
            read_only = S3ObjectRepository(_config(read_only=True), client=_S3())
            with self.assertRaisesRegex(S3RepositoryError, "read-only"):
                read_only.upload_image_set(root, "lv-one")



    def test_p2v_inventory_and_download_reject_duplicate_metadata_keys(self):
        payload = b"qcow2-payload"
        digest = hashlib.sha256(payload).hexdigest()
        metadata = (
            '{"schema_version":1,"schema_version":1,"image_id":"server",'
            '"format":"qcow2","source_device":"/dev/sda","virtual_size_bytes":8192,'
            '"logical_sector_size":512,"file_size_bytes":13,'
            '"qcow2_sha256":"' + digest + '","verified":true,"bootability_note":"note"}'
        ).encode("utf-8")
        client = _S3()
        client.objects["server-a/images/server/server.qcow2"] = (
            payload, {"sha256": digest},
        )
        client.objects["server-a/images/server.p2v.json"] = (metadata, {})
        repository = S3ObjectRepository(_config(), client=client)
        with self.assertRaisesRegex(S3RepositoryError, "cannot read P2V metadata"):
            repository.list_p2v_images()
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(S3RepositoryError, "unavailable or invalid"):
                repository.download_p2v("server", Path(temporary) / "export")

    def test_p2v_inventory_rejects_oversized_metadata(self):
        client = _S3()
        client.objects["server-a/images/server.p2v.json"] = (b" " * (64 * 1024 + 1), {})
        repository = S3ObjectRepository(_config(), client=client)
        with self.assertRaisesRegex(S3RepositoryError, "cannot read P2V metadata"):
            repository.list_p2v_images()

    def test_p2v_inventory_and_download_reject_metadata_without_geometry(self):
        payload = b"qcow2-payload"
        digest = hashlib.sha256(payload).hexdigest()
        metadata = {
            "schema_version": 1, "image_id": "server", "format": "qcow2",
            "source_device": "/dev/sda", "virtual_size_bytes": 8192,
            "file_size_bytes": len(payload), "qcow2_sha256": digest,
            "verified": True, "bootability_note": "note",
        }
        import json
        client = _S3()
        client.objects["server-a/images/server/server.qcow2"] = (
            payload, {"sha256": digest},
        )
        client.objects["server-a/images/server.p2v.json"] = (
            json.dumps(metadata).encode("utf-8"), {},
        )
        repository = S3ObjectRepository(_config(), client=client)
        self.assertEqual(repository.list_p2v_images(), [])
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(S3RepositoryError, "metadata schema or identity"):
                repository.download_p2v("server", Path(temporary) / "export")


    def test_p2v_inventory_and_download_reject_fractional_sector_size(self):
        payload = b"qcow2-payload"
        digest = hashlib.sha256(payload).hexdigest()
        metadata = {
            "schema_version": 1, "image_id": "server", "format": "qcow2",
            "source_device": "/dev/sda", "virtual_size_bytes": 8192,
            "logical_sector_size": 512.0, "file_size_bytes": len(payload),
            "qcow2_sha256": digest, "verified": True, "bootability_note": "note",
        }
        import json
        client = _S3()
        client.objects["server-a/images/server/server.qcow2"] = (
            payload, {"sha256": digest},
        )
        client.objects["server-a/images/server.p2v.json"] = (
            json.dumps(metadata).encode("utf-8"), {},
        )
        repository = S3ObjectRepository(_config(), client=client)
        self.assertEqual(repository.list_p2v_images(), [])
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(S3RepositoryError, "metadata schema or identity"):
                repository.download_p2v("server", Path(temporary) / "export")

    def test_p2v_inventory_rejects_boolean_schema_version(self):
        payload = b"qcow2-payload"
        digest = hashlib.sha256(payload).hexdigest()
        metadata = {
            "schema_version": True, "image_id": "server", "format": "qcow2",
            "source_device": "/dev/sda", "virtual_size_bytes": 8192,
            "logical_sector_size": 512, "file_size_bytes": len(payload),
            "qcow2_sha256": digest, "verified": True, "bootability_note": "note",
        }
        import json
        client = _S3()
        client.objects["server-a/images/server/server.qcow2"] = (
            payload, {"sha256": digest},
        )
        client.objects["server-a/images/server.p2v.json"] = (
            json.dumps(metadata).encode("utf-8"), {},
        )
        repository = S3ObjectRepository(_config(), client=client)
        self.assertEqual(repository.list_p2v_images(), [])

    def test_p2v_publication_requires_complete_geometry_and_integer_schema_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            qcow2 = root / "server.qcow2"
            payload = b"qcow2-payload"
            qcow2.write_bytes(payload)
            import json
            digest = hashlib.sha256(payload).hexdigest()
            base = {
                "schema_version": 1, "image_id": "server", "format": "qcow2",
                "source_device": "/dev/sda", "virtual_size_bytes": 8192,
                "logical_sector_size": 512, "file_size_bytes": len(payload),
                "qcow2_sha256": digest, "verified": True, "bootability_note": "note",
            }
            repository = S3ObjectRepository(_config(), client=_S3())
            for invalid in (
                {key: value for key, value in base.items() if key != "logical_sector_size"},
                {**base, "schema_version": True},
                {**base, "logical_sector_size": True},
                {**base, "logical_sector_size": 512.0},
            ):
                sidecar = root / "server.p2v.json"
                sidecar.write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(metadata=invalid):
                    with self.assertRaisesRegex(S3RepositoryError, "schema or identity"):
                        repository.publish_p2v("server", qcow2, sidecar)

    def test_p2v_publication_commits_qcow2_before_metadata_and_lists_verified_entry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            qcow2 = root / "server.qcow2"
            qcow2.write_bytes(b"qcow2-payload")
            digest = hashlib.sha256(qcow2.read_bytes()).hexdigest()
            metadata = {
                "schema_version": 1, "image_id": "server", "format": "qcow2",
                "source_device": "/dev/sda", "virtual_size_bytes": 8192,
                "logical_sector_size": 4096,
                "file_size_bytes": qcow2.stat().st_size, "qcow2_sha256": digest,
                "verified": True, "bootability_note": "Guest boot may require driver changes.",
            }
            sidecar = root / "server.p2v.json"
            import json
            sidecar.write_text(json.dumps(metadata), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            result = repository.publish_p2v("server", qcow2, sidecar)
            self.assertTrue(result["committed"])
            self.assertEqual([event[1] for event in client.events], [
                "server-a/images/server/server.qcow2", "server-a/images/server.p2v.json",
            ])
            images = repository.list_images()
            self.assertEqual(len(images), 1)
            self.assertEqual(images[0]["image_type"], "virtual_disk")
            self.assertTrue(images[0]["verified"])

    def test_p2v_download_verifies_qcow2_and_publishes_sidecar_last(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            qcow2 = root / "server.qcow2"
            payload = b"verified qcow2 export payload"
            qcow2.write_bytes(payload)
            metadata = {
                "schema_version": 1, "image_id": "server", "format": "qcow2",
                "source_device": "/dev/sda", "virtual_size_bytes": 16384,
                "logical_sector_size": 512,
                "file_size_bytes": len(payload), "qcow2_sha256": hashlib.sha256(payload).hexdigest(),
                "verified": True, "bootability_note": "Guest boot may require driver changes.",
            }
            import json
            sidecar = root / "server.p2v.json"
            sidecar.write_text(json.dumps(metadata), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            repository.publish_p2v("server", qcow2, sidecar)
            destination = root / "export"
            downloaded_sidecar = repository.download_p2v("server", destination)
            self.assertEqual((destination / "server.qcow2").read_bytes(), payload)
            self.assertEqual(downloaded_sidecar.read_bytes(), sidecar.read_bytes())
            self.assertEqual(sorted(path.name for path in destination.iterdir()),
                             ["server.p2v.json", "server.qcow2"])
            # A second verified export is idempotent and does not overwrite files.
            self.assertEqual(repository.download_p2v("server", destination), downloaded_sidecar)

    def test_p2v_download_rejects_corrupt_remote_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            qcow2 = root / "server.qcow2"
            payload = b"verified qcow2 export payload"
            qcow2.write_bytes(payload)
            metadata = {
                "schema_version": 1, "image_id": "server", "format": "qcow2",
                "source_device": "/dev/sda", "virtual_size_bytes": 16384,
                "logical_sector_size": 512,
                "file_size_bytes": len(payload), "qcow2_sha256": hashlib.sha256(payload).hexdigest(),
                "verified": True, "bootability_note": "note",
            }
            import json
            sidecar = root / "server.p2v.json"
            sidecar.write_text(json.dumps(metadata), encoding="utf-8")
            client = _S3()
            repository = S3ObjectRepository(_config(), client=client)
            repository.publish_p2v("server", qcow2, sidecar)
            client.objects["server-a/images/server/server.qcow2"] = (b"corrupt", {"sha256": metadata["qcow2_sha256"]})
            with self.assertRaisesRegex(S3RepositoryError, "committed QCOW2 object"):
                repository.download_p2v("server", root / "export")

    def test_p2v_publication_rejects_changed_qcow2(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            qcow2 = root / "server.qcow2"
            qcow2.write_bytes(b"modified")
            sidecar = root / "server.p2v.json"
            import json
            sidecar.write_text(json.dumps({
                "schema_version": 1, "image_id": "server", "format": "qcow2",
                "source_device": "/dev/sda", "virtual_size_bytes": 8192,
                "logical_sector_size": 512,
                "file_size_bytes": 10, "qcow2_sha256": "0" * 64,
                "verified": True, "bootability_note": "note",
            }), encoding="utf-8")
            repository = S3ObjectRepository(_config(), client=_S3())
            with self.assertRaisesRegex(S3RepositoryError, "does not match"):
                repository.publish_p2v("server", qcow2, sidecar)

    def test_multipart_upload_rejects_more_than_s3_part_limit_before_starting(self):
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "sparse-large-image.raw"
            part_size = 5 * 1024 * 1024
            payload.touch()
            with payload.open("r+b") as stream:
                stream.truncate(part_size * 10_000 + 1)
            client = _S3()
            repository = S3ObjectRepository(
                _config(), client=client, part_size=part_size,
                multipart_threshold=part_size,
            )
            with self.assertRaisesRegex(S3RepositoryError, "at most 10000"):
                repository._put_file(
                    payload, "server-a/images/too-many-parts.raw",
                    "0" * 64, payload.stat().st_size,
                )
            self.assertEqual(client.uploads, {})
            self.assertEqual(client.objects, {})

    def test_multipart_upload_failure_aborts_incomplete_upload(self):
        class FailingMultipartS3(_S3):
            def upload_part(self, *, Bucket, Key, UploadId, PartNumber, Body):
                raise RuntimeError("simulated part transfer failure")

        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "large-image.raw"
            payload.write_bytes(b"x" * (5 * 1024 * 1024))
            client = FailingMultipartS3()
            repository = S3ObjectRepository(
                _config(), client=client,
                part_size=5 * 1024 * 1024,
                multipart_threshold=5 * 1024 * 1024,
            )
            with self.assertRaisesRegex(S3RepositoryError, "multipart upload failed"):
                repository._put_file(
                    payload, "server-a/images/large-image.raw",
                    hashlib.sha256(payload.read_bytes()).hexdigest(),
                    payload.stat().st_size,
                )
            self.assertEqual(client.uploads, {})
            self.assertEqual(client.objects, {})


if __name__ == "__main__":
    unittest.main()
