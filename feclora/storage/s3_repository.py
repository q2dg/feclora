"""S3-compatible object repository primitives.

This module deliberately exposes object operations rather than a FUSE mount.
Image artifacts are immutable objects; the validated manifest is the commit
marker and is always uploaded after its payload objects.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .image_manifest import ImageManifest, MAX_MANIFEST_BYTES


class S3RepositoryError(RuntimeError):
    """An S3 object repository operation failed safely."""


_IMAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_ACCESS_KEY = re.compile(r"^[A-Za-z0-9/+=_-]{8,128}$")
_PREFIX_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.=-]{0,127}$")
_OBJECT_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.=-]{0,254}$")
_CHUNK = 1024 * 1024
_DEFAULT_PART_SIZE = 64 * 1024 * 1024
_MULTIPART_THRESHOLD = 64 * 1024 * 1024
_P2V_METADATA_MAX_BYTES = 64 * 1024


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _load_p2v_metadata(document: str | bytes):
    import json
    return json.loads(document, object_pairs_hook=_unique_json_object)


@dataclass(frozen=True)
class S3RepositoryConfig:
    endpoint_url: str | None
    region: str
    bucket: str
    prefix: str
    access_key_id: str
    secret_access_key: str
    read_only: bool = False

    def __post_init__(self) -> None:
        if self.endpoint_url is not None:
            from urllib.parse import urlsplit
            if not isinstance(self.endpoint_url, str):
                raise S3RepositoryError("S3 endpoint must be an HTTPS URL")
            try:
                parsed = urlsplit(self.endpoint_url)
                hostname = parsed.hostname
                port = parsed.port
            except ValueError as exc:
                raise S3RepositoryError("S3 endpoint URL is malformed") from exc
            if (parsed.scheme != "https" or not hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment
                    or (port is not None and not 1 <= port <= 65535)):
                raise S3RepositoryError(
                    "S3 endpoint must be a valid HTTPS URL without user info, query or fragment"
                )
        if not isinstance(self.region, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", self.region):
            raise S3RepositoryError("S3 region is invalid")
        if (not isinstance(self.bucket, str) or not _BUCKET.fullmatch(self.bucket)
                or ".." in self.bucket or ".-" in self.bucket or "-." in self.bucket
                or re.fullmatch(r"\d+\.\d+\.\d+\.\d+", self.bucket)):
            raise S3RepositoryError("S3 bucket name is invalid")
        if not isinstance(self.prefix, str) or len(self.prefix) > 512:
            raise S3RepositoryError("S3 prefix is invalid")
        normalized_prefix = self.prefix.strip("/")
        components = normalized_prefix.split("/") if normalized_prefix else []
        if any(not _PREFIX_COMPONENT.fullmatch(item) for item in components):
            raise S3RepositoryError("S3 prefix contains an unsafe path component")
        if not isinstance(self.access_key_id, str) or not _ACCESS_KEY.fullmatch(self.access_key_id):
            raise S3RepositoryError("S3 access key ID is invalid")
        if (not isinstance(self.secret_access_key, str)
                or not 8 <= len(self.secret_access_key) <= 256
                or any(ord(char) < 33 or ord(char) > 126 for char in self.secret_access_key)):
            raise S3RepositoryError("S3 secret access key is invalid")
        if not isinstance(self.read_only, bool):
            raise S3RepositoryError("S3 read_only must be boolean")


class S3ObjectRepository:
    """S3 image-set transfer with immutable keys and manifest-last commits."""

    def __init__(
        self,
        config: S3RepositoryConfig,
        *,
        client: Any | None = None,
        part_size: int = _DEFAULT_PART_SIZE,
        multipart_threshold: int = _MULTIPART_THRESHOLD,
        progress: Callable[[int, int], None] | None = None,
    ) -> None:
        if part_size < 5 * 1024 * 1024 or part_size > 5 * 1024 * 1024 * 1024:
            raise S3RepositoryError("multipart part size must be between 5 MiB and 5 GiB")
        if multipart_threshold < part_size or multipart_threshold > 5 * 1024 * 1024 * 1024:
            raise S3RepositoryError("multipart threshold must be at least one part and no more than 5 GiB")
        self.config = config
        self.part_size = part_size
        self.multipart_threshold = multipart_threshold
        self.progress = progress
        if client is None:
            try:
                import boto3
                from botocore.config import Config
                client = boto3.client(
                    "s3",
                    endpoint_url=config.endpoint_url,
                    region_name=config.region,
                    aws_access_key_id=config.access_key_id,
                    aws_secret_access_key=config.secret_access_key,
                    verify=True,
                    config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
                )
            except Exception as exc:
                raise S3RepositoryError(f"cannot initialize the S3 client: {exc}") from exc
        self.client = client
        self.prefix = config.prefix.strip("/")

    def _key(self, name: str) -> str:
        if (not isinstance(name, str) or not name or name.startswith("/")
                or name.endswith("/") or "\\" in name or "\x00" in name):
            raise S3RepositoryError("object key is unsafe")
        components = name.split("/")
        if any(not _OBJECT_COMPONENT.fullmatch(item) for item in components):
            raise S3RepositoryError("object key contains an unsafe path component")
        return f"{self.prefix}/{name}" if self.prefix else name

    def _manifest_key(self, image_id: str) -> str:
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise S3RepositoryError("image identifier is invalid")
        return self._key(f"{image_id}.manifest.json")

    def _artifact_key(self, image_id: str, filename: str) -> str:
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise S3RepositoryError("image identifier is invalid")
        return self._key(f"{image_id}/{filename}")

    def _report(self, done: int, total: int) -> None:
        if self.progress is not None:
            self.progress(done, total)

    @staticmethod
    def _require_directory(path: Path) -> None:
        try:
            info = path.lstat()
        except OSError as exc:
            raise S3RepositoryError("local S3 staging directory is unavailable") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise S3RepositoryError("local S3 staging path must be a real directory, not a symlink")

    @staticmethod
    def _prepare_private_directory(path: Path) -> None:
        """Create a private staging directory, but never chmod an existing user directory."""
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = path.lstat()
        except OSError as exc:
            raise S3RepositoryError("local S3 staging directory is unavailable") from exc
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            raise S3RepositoryError(
                "local S3 staging directory must be a real directory owned by this process and private (0700)"
            )

    @staticmethod
    def _require_regular_file(path: Path) -> None:
        try:
            info = path.lstat()
        except OSError as exc:
            raise S3RepositoryError(f"local image component is unavailable: {path.name}") from exc
        if not stat.S_ISREG(info.st_mode):
            raise S3RepositoryError(f"local image component is not a regular file: {path.name}")

    @classmethod
    def _link_verified_file(
        cls, temporary: Path, destination: Path, *, expected_size: int,
        expected_sha256: str, description: str,
    ) -> None:
        try:
            os.link(temporary, destination, follow_symlinks=False)
        except FileExistsError:
            cls._require_regular_file(destination)
            size, digest = cls._digest(destination)
            if size != expected_size or digest != expected_sha256:
                raise S3RepositoryError(
                    f"local {description} destination was concurrently created with different content"
                )

    @classmethod
    def _link_verified_bytes(
        cls, temporary: Path, destination: Path, expected: bytes,
        *, max_bytes: int, description: str,
    ) -> None:
        try:
            os.link(temporary, destination, follow_symlinks=False)
        except FileExistsError:
            cls._require_regular_file(destination)
            existing = cls._read_regular_file_bounded(destination, max_bytes, description)
            if existing != expected:
                raise S3RepositoryError(
                    f"local {description} destination was concurrently created with different content"
                )

    @staticmethod
    def _open_regular_file(path: Path):
        """Open a regular file without following a symlink at the final path component."""
        fd = -1
        try:
            fd = os.open(
                path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
            )
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise S3RepositoryError(f"local image component is not a regular file: {path.name}")
            stream = os.fdopen(fd, "rb")
            fd = -1
            return stream
        except S3RepositoryError:
            raise
        except OSError as exc:
            raise S3RepositoryError(f"local image component is unavailable: {path.name}") from exc
        finally:
            if fd >= 0:
                os.close(fd)

    @staticmethod
    def _read_regular_file_bounded(path: Path, max_bytes: int, description: str) -> bytes:
        """Read a regular, non-symlink file through one bounded file descriptor."""
        fd = -1
        try:
            fd = os.open(
                path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
            )
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                raise S3RepositoryError(f"{description} is not a bounded regular file")
            with os.fdopen(fd, "rb") as source:
                fd = -1
                data = source.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise S3RepositoryError(f"{description} exceeds its {max_bytes}-byte size limit")
            return data
        except S3RepositoryError:
            raise
        except OSError as exc:
            raise S3RepositoryError(f"cannot safely read {description}: {exc}") from exc
        finally:
            if fd >= 0:
                os.close(fd)

    @staticmethod
    def _read_body_bounded(body: Any, max_bytes: int) -> bytes:
        """Read a streaming response to EOF without ever retaining more than limit + 1."""
        data = bytearray()
        while len(data) <= max_bytes:
            chunk = body.read(min(_CHUNK, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)

    def download_small_object(self, name: str, *, max_bytes: int) -> bytes:
        """Download one bounded object, intended for small control documents."""
        if (isinstance(max_bytes, bool) or not isinstance(max_bytes, int)
                or not 1 <= max_bytes <= 64 * 1024):
            raise S3RepositoryError("small-object limit must be between 1 byte and 64 KiB")
        key = self._key(name)
        try:
            response = self.client.get_object(Bucket=self.config.bucket, Key=key)
            body = response["Body"]
            try:
                data = self._read_body_bounded(body, max_bytes)
            finally:
                body.close()
        except Exception as exc:
            raise S3RepositoryError(f"cannot download S3 object {key}: {exc}") from exc
        if not isinstance(data, bytes) or not 1 <= len(data) <= max_bytes:
            raise S3RepositoryError(f"S3 object {key} must contain between 1 byte and {max_bytes} bytes")
        return data

    def _read_remote_control_object(self, key: str, *, max_bytes: int) -> bytes:
        try:
            response = self.client.get_object(Bucket=self.config.bucket, Key=key)
            body = response["Body"]
            try:
                data = self._read_body_bounded(body, max_bytes)
            finally:
                body.close()
        except Exception as exc:
            raise S3RepositoryError(f"cannot confirm S3 commit object {key}: {exc}") from exc
        if len(data) > max_bytes:
            raise S3RepositoryError(f"S3 commit object {key} exceeds its size limit")
        return data

    def check_connection(self) -> dict[str, Any]:
        """Verify bucket access without changing remote state."""
        try:
            self.client.head_bucket(Bucket=self.config.bucket)
            response = self.client.list_objects_v2(
                Bucket=self.config.bucket,
                Prefix=(self.prefix + "/") if self.prefix else "",
                MaxKeys=1,
            )
        except Exception as exc:
            raise S3RepositoryError(f"S3 endpoint or bucket is unavailable: {exc}") from exc
        return {
            "reachable": True,
            "bucket_accessible": True,
            "prefix_has_objects": bool(response.get("Contents")),
        }

    def _head(self, key: str) -> dict[str, Any] | None:
        try:
            return self.client.head_object(Bucket=self.config.bucket, Key=key)
        except Exception as exc:
            response = getattr(exc, "response", {})
            code = str(response.get("Error", {}).get("Code", ""))
            status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in {"404", "NoSuchKey", "NotFound"} or status == 404:
                return None
            raise S3RepositoryError(f"cannot inspect S3 object {key}: {exc}") from exc

    def _exists(self, key: str) -> bool:
        return self._head(key) is not None

    def _verify_remote_object(self, key: str, expected_sha256: str, expected_size: int) -> None:
        """Verify the actual bytes of an existing immutable object.

        S3 user metadata is only an assertion supplied by the uploader; it is
        not evidence that the object body has the advertised digest. Read the
        body with a strict size bound before reusing an existing key.
        """
        try:
            response = self.client.get_object(Bucket=self.config.bucket, Key=key)
            body = response["Body"]
            digest = hashlib.sha256()
            size = 0
            try:
                while True:
                    chunk = body.read(_CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > expected_size:
                        raise S3RepositoryError(
                            f"existing S3 object exceeds its expected size: {key}"
                        )
                    digest.update(chunk)
            finally:
                body.close()
        except S3RepositoryError:
            raise
        except Exception as exc:
            raise S3RepositoryError(f"cannot verify existing S3 object {key}: {exc}") from exc
        if size != expected_size or digest.hexdigest() != expected_sha256:
            raise S3RepositoryError(
                f"existing S3 object failed size or SHA-256 verification: {key}"
            )

    def _put_file(self, path: Path, key: str, expected_sha256: str, expected_size: int) -> None:
        existing = self._head(key)
        if existing is not None:
            metadata = existing.get("Metadata", {})
            if (existing.get("ContentLength") == expected_size
                    and metadata.get("sha256") == expected_sha256):
                return
            raise S3RepositoryError(f"refusing to overwrite a different existing S3 object: {key}")

        upload_id = None
        completed = False
        try:
            with self._open_regular_file(path) as source:
                if os.fstat(source.fileno()).st_size != expected_size:
                    raise S3RepositoryError(
                        f"local artifact size changed before upload: {path.name}"
                    )
                if expected_size < self.multipart_threshold:
                    try:
                        self.client.put_object(
                            Bucket=self.config.bucket, Key=key, Body=source,
                            ContentLength=expected_size,
                            Metadata={"sha256": expected_sha256},
                            IfNoneMatch="*",
                        )
                    except Exception as exc:
                        raise S3RepositoryError(f"cannot upload S3 object {key}: {exc}") from exc
                    return

                part_count = (expected_size + self.part_size - 1) // self.part_size
                if part_count > 10_000:
                    raise S3RepositoryError(
                        f"artifact requires {part_count} multipart parts; S3 supports at most 10000"
                    )
                response = self.client.create_multipart_upload(
                    Bucket=self.config.bucket, Key=key,
                    Metadata={"sha256": expected_sha256},
                )
                upload_id = response["UploadId"]
                parts = []
                number = 1
                while True:
                    chunk = source.read(self.part_size)
                    if not chunk:
                        break
                    result = self.client.upload_part(
                        Bucket=self.config.bucket, Key=key, UploadId=upload_id,
                        PartNumber=number, Body=chunk,
                    )
                    parts.append({"PartNumber": number, "ETag": result["ETag"]})
                    number += 1
                # Conditional completion is required to preserve immutable keys.
                self.client.complete_multipart_upload(
                    Bucket=self.config.bucket, Key=key, UploadId=upload_id,
                    MultipartUpload={"Parts": parts}, IfNoneMatch="*",
                )
                completed = True
        except S3RepositoryError:
            raise
        except Exception as exc:
            if upload_id is not None:
                raise S3RepositoryError(f"multipart upload failed for {key}: {exc}") from exc
            raise S3RepositoryError(f"cannot upload S3 object {key}: {exc}") from exc
        finally:
            if upload_id is not None and not completed:
                try:
                    self.client.abort_multipart_upload(
                        Bucket=self.config.bucket, Key=key, UploadId=upload_id,
                    )
                except Exception:
                    pass

    @staticmethod
    def _digest(path: Path) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        with S3ObjectRepository._open_regular_file(path) as source:
            while True:
                chunk = source.read(_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
        return size, digest.hexdigest()

    def upload_image_set(self, repository: str | os.PathLike[str], image_id: str) -> dict[str, Any]:
        """Upload every payload first and publish its manifest as the commit marker."""
        if self.config.read_only:
            raise S3RepositoryError("S3 repository is configured read-only")
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise S3RepositoryError("image identifier is invalid")
        root = Path(repository)
        self._require_directory(root)
        manifest_path = root / f"{image_id}.manifest.json"
        try:
            manifest_bytes = self._read_regular_file_bounded(
                manifest_path, MAX_MANIFEST_BYTES, "local image manifest",
            )
            manifest = ImageManifest.from_json(manifest_bytes.decode("utf-8"))
        except Exception as exc:
            raise S3RepositoryError(f"local image manifest is invalid or unavailable: {exc}") from exc
        if manifest.image_id != image_id:
            raise S3RepositoryError("manifest image identifier does not match its filename")
        manifest_key = self._manifest_key(image_id)
        if self._exists(manifest_key):
            raise S3RepositoryError("refusing to overwrite an existing committed image")

        total = sum(item.size_bytes for item in manifest.artifacts)
        completed = 0
        for artifact in manifest.artifacts:
            path = root / artifact.filename
            try:
                self._require_regular_file(path)
                size, digest = self._digest(path)
            except OSError as exc:
                raise S3RepositoryError(f"image artifact is unavailable: {artifact.filename}") from exc
            if size != artifact.size_bytes or digest != artifact.sha256:
                raise S3RepositoryError(f"image artifact failed local integrity verification: {artifact.filename}")
            key = self._artifact_key(image_id, artifact.filename)
            self._put_file(path, key, digest, size)
            uploaded = self._head(key)
            if (uploaded is None or uploaded.get("ContentLength") != size
                    or uploaded.get("Metadata", {}).get("sha256") != digest):
                raise S3RepositoryError(f"S3 object failed post-upload verification: {artifact.filename}")
            self._verify_remote_object(key, digest, size)
            completed += size
            self._report(completed, total)

        try:
            self.client.put_object(
                Bucket=self.config.bucket, Key=manifest_key, Body=manifest_bytes,
                ContentLength=len(manifest_bytes), ContentType="application/json",
                IfNoneMatch="*",
            )
        except Exception as exc:
            # A timeout or a competing identical publisher may have committed
            # the exact marker despite the failed response. Confirm bytes, not
            # just object existence, before treating the operation as complete.
            try:
                existing = self._read_remote_control_object(
                    manifest_key, max_bytes=MAX_MANIFEST_BYTES,
                )
            except S3RepositoryError:
                raise S3RepositoryError(
                    f"image payloads uploaded but manifest commit failed: {exc}"
                ) from exc
            if existing != manifest_bytes:
                raise S3RepositoryError(
                    f"image payloads uploaded but a different manifest won the commit race: {exc}"
                ) from exc
        return {"image_id": image_id, "artifact_count": len(manifest.artifacts), "committed": True}

    def publish_p2v(self, image_id: str, qcow2_path: str | os.PathLike[str],
                    metadata_path: str | os.PathLike[str]) -> dict[str, Any]:
        """Publish a QCOW2 object and its metadata sidecar, with sidecar last."""
        if self.config.read_only:
            raise S3RepositoryError("S3 repository is configured read-only")
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise S3RepositoryError("P2V image identifier is invalid")
        qcow2, metadata_file = Path(qcow2_path), Path(metadata_path)
        self._require_regular_file(qcow2)
        self._require_regular_file(metadata_file)
        try:
            metadata_bytes = self._read_regular_file_bounded(
                metadata_file, _P2V_METADATA_MAX_BYTES, "local P2V metadata",
            )
            metadata = _load_p2v_metadata(metadata_bytes.decode("utf-8"))
        except Exception as exc:
            raise S3RepositoryError("P2V metadata is invalid") from exc
        required = {
            "schema_version", "image_id", "format", "source_device", "virtual_size_bytes",
            "logical_sector_size", "file_size_bytes", "qcow2_sha256", "verified",
            "bootability_note",
        }
        if (not isinstance(metadata, dict) or set(metadata) != required
                or isinstance(metadata.get("schema_version"), bool) or metadata.get("schema_version") != 1
                or metadata.get("image_id") != image_id or metadata.get("format") != "qcow2"
                or metadata.get("verified") is not True
                or not isinstance(metadata.get("source_device"), str)
                or not metadata["source_device"].startswith("/dev/")
                or not isinstance(metadata.get("bootability_note"), str)
                or isinstance(metadata.get("logical_sector_size"), bool)
                or not isinstance(metadata.get("logical_sector_size"), int)
                            or metadata.get("logical_sector_size") not in {512, 4096}
                or isinstance(metadata.get("file_size_bytes"), bool)
                or not isinstance(metadata.get("file_size_bytes"), int) or metadata["file_size_bytes"] <= 0
                or isinstance(metadata.get("virtual_size_bytes"), bool)
                or not isinstance(metadata.get("virtual_size_bytes"), int) or metadata["virtual_size_bytes"] <= 0):
            raise S3RepositoryError("P2V metadata schema or identity is invalid")
        size, digest = self._digest(qcow2)
        if (size <= 0 or metadata.get("file_size_bytes") != size
                or metadata.get("qcow2_sha256") != digest):
            raise S3RepositoryError("QCOW2 file does not match its verified P2V metadata")
        object_key = self._artifact_key(image_id, f"{image_id}.qcow2")
        commit_key = self._key(f"{image_id}.p2v.json")
        if self._exists(commit_key):
            raise S3RepositoryError("refusing to overwrite an existing committed P2V image")
        self._put_file(qcow2, object_key, digest, size)
        uploaded = self._head(object_key)
        if (uploaded is None or uploaded.get("ContentLength") != size
                or uploaded.get("Metadata", {}).get("sha256") != digest):
            raise S3RepositoryError("QCOW2 object failed post-upload verification")
        self._verify_remote_object(object_key, digest, size)
        try:
            self.client.put_object(
                Bucket=self.config.bucket, Key=commit_key, Body=metadata_bytes,
                ContentLength=len(metadata_bytes), ContentType="application/json",
                Metadata={"sha256": hashlib.sha256(metadata_bytes).hexdigest()}, IfNoneMatch="*",
            )
        except Exception as exc:
            try:
                existing = self._read_remote_control_object(
                    commit_key, max_bytes=_P2V_METADATA_MAX_BYTES,
                )
            except S3RepositoryError:
                raise S3RepositoryError(f"QCOW2 uploaded but P2V metadata commit failed: {exc}") from exc
            if existing != metadata_bytes:
                raise S3RepositoryError(
                    f"QCOW2 uploaded but different P2V metadata won the commit race: {exc}"
                ) from exc
        return {"image_id": image_id, "format": "qcow2", "committed": True,
                "file_size_bytes": size, "sha256": digest}

    def list_p2v_images(self) -> list[dict[str, Any]]:
        """List only P2V entries whose metadata and QCOW2 object agree."""
        prefix = f"{self.prefix}/" if self.prefix else ""
        paginator = self.client.get_paginator("list_objects_v2")
        result = []
        try:
            for page in paginator.paginate(Bucket=self.config.bucket, Prefix=prefix):
                for item in page.get("Contents", []):
                    key = item.get("Key", "")
                    filename = key[len(prefix):] if key.startswith(prefix) else ""
                    if not filename.endswith(".p2v.json") or "/" in filename:
                        continue
                    image_id = filename[:-len(".p2v.json")]
                    if not _IMAGE_ID.fullmatch(image_id) or key != self._key(f"{image_id}.p2v.json"):
                        continue
                    try:
                        response = self.client.get_object(Bucket=self.config.bucket, Key=key)
                        body = response["Body"]
                        try:
                            metadata_bytes = self._read_body_bounded(body, _P2V_METADATA_MAX_BYTES)
                            if len(metadata_bytes) > _P2V_METADATA_MAX_BYTES:
                                raise ValueError("P2V metadata exceeds the supported size limit")
                            metadata = _load_p2v_metadata(metadata_bytes.decode("utf-8"))
                        finally:
                            body.close()
                    except Exception as exc:
                        raise S3RepositoryError(f"cannot read P2V metadata {key}: {exc}") from exc
                    required = {
                        "schema_version", "image_id", "format", "source_device", "virtual_size_bytes",
                        "logical_sector_size", "file_size_bytes", "qcow2_sha256", "verified",
                        "bootability_note",
                    }
                    if (not isinstance(metadata, dict) or set(metadata) != required
                            or isinstance(metadata.get("schema_version"), bool) or metadata.get("schema_version") != 1
                            or metadata.get("image_id") != image_id or metadata.get("format") != "qcow2"
                            or metadata.get("verified") is not True
                            or not isinstance(metadata.get("source_device"), str)
                            or not metadata["source_device"].startswith("/dev/")
                            or not isinstance(metadata.get("bootability_note"), str)
                            or isinstance(metadata.get("virtual_size_bytes"), bool)
                            or not isinstance(metadata.get("virtual_size_bytes"), int) or metadata["virtual_size_bytes"] <= 0
                            or isinstance(metadata.get("logical_sector_size"), bool)
                            or not isinstance(metadata.get("logical_sector_size"), int)
                or metadata.get("logical_sector_size") not in {512, 4096}
                            or isinstance(metadata.get("file_size_bytes"), bool)
                            or not isinstance(metadata.get("file_size_bytes"), int) or metadata["file_size_bytes"] <= 0
                            or not isinstance(metadata.get("qcow2_sha256"), str)
                            or not re.fullmatch(r"[0-9a-f]{64}", metadata["qcow2_sha256"])):
                        continue
                    head = self._head(self._artifact_key(image_id, f"{image_id}.qcow2"))
                    if (head is None or head.get("ContentLength") != metadata.get("file_size_bytes")
                            or head.get("Metadata", {}).get("sha256") != metadata.get("qcow2_sha256")):
                        continue
                    result.append({"image_id": image_id, "image_type": "virtual_disk", "format": "qcow2",
                                   "source_size_bytes": metadata.get("virtual_size_bytes"),
                                   "artifact_bytes": metadata.get("file_size_bytes"), "artifact_count": 1,
                                   "encrypted": False, "verified": True})
        except Exception as exc:
            if isinstance(exc, S3RepositoryError):
                raise
            raise S3RepositoryError(f"S3 P2V inventory failed: {exc}") from exc
        return sorted(result, key=lambda item: item["image_id"])


    def download_p2v(self, image_id: str, destination: str | os.PathLike[str]) -> Path:
        """Download a committed QCOW2 and its sidecar, verifying both before publication."""
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise S3RepositoryError("P2V image identifier is invalid")
        root = Path(destination)
        self._prepare_private_directory(root)

        metadata_key = self._key(f"{image_id}.p2v.json")
        object_key = self._artifact_key(image_id, f"{image_id}.qcow2")
        try:
            metadata_response = self.client.get_object(Bucket=self.config.bucket, Key=metadata_key)
            metadata_body = metadata_response["Body"]
            try:
                metadata_bytes = self._read_body_bounded(metadata_body, _P2V_METADATA_MAX_BYTES)
            finally:
                metadata_body.close()
            if len(metadata_bytes) > _P2V_METADATA_MAX_BYTES:
                raise S3RepositoryError("P2V metadata exceeds the supported size limit")
            metadata = _load_p2v_metadata(metadata_bytes.decode("utf-8"))
        except S3RepositoryError:
            raise
        except Exception as exc:
            raise S3RepositoryError(f"committed P2V metadata is unavailable or invalid: {exc}") from exc

        required = {
            "schema_version", "image_id", "format", "source_device", "virtual_size_bytes",
            "logical_sector_size", "file_size_bytes", "qcow2_sha256", "verified",
            "bootability_note",
        }
        if (not isinstance(metadata, dict) or set(metadata) != required
                or isinstance(metadata.get("schema_version"), bool) or metadata.get("schema_version") != 1
                or metadata.get("image_id") != image_id or metadata.get("format") != "qcow2"
                or metadata.get("verified") is not True
                or not isinstance(metadata.get("source_device"), str)
                or not metadata["source_device"].startswith("/dev/")
                or not isinstance(metadata.get("bootability_note"), str)
                or isinstance(metadata.get("virtual_size_bytes"), bool)
                or not isinstance(metadata.get("virtual_size_bytes"), int) or metadata["virtual_size_bytes"] <= 0
                or isinstance(metadata.get("logical_sector_size"), bool)
                or not isinstance(metadata.get("logical_sector_size"), int)
                or metadata.get("logical_sector_size") not in {512, 4096}
                or isinstance(metadata.get("file_size_bytes"), bool)
                or not isinstance(metadata.get("file_size_bytes"), int) or metadata["file_size_bytes"] <= 0
                or not isinstance(metadata.get("qcow2_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", metadata["qcow2_sha256"])):
            raise S3RepositoryError("P2V metadata schema or identity is invalid")

        head = self._head(object_key)
        if (head is None or head.get("ContentLength") != metadata["file_size_bytes"]
                or head.get("Metadata", {}).get("sha256") != metadata["qcow2_sha256"]):
            raise S3RepositoryError("committed QCOW2 object does not match its P2V metadata")

        qcow2_path = root / f"{image_id}.qcow2"
        sidecar_path = root / f"{image_id}.p2v.json"
        if os.path.lexists(qcow2_path):
            self._require_regular_file(qcow2_path)
            size, digest = self._digest(qcow2_path)
            if size != metadata["file_size_bytes"] or digest != metadata["qcow2_sha256"]:
                raise S3RepositoryError("local P2V destination already contains a different QCOW2")
        else:
            temporary = root / f".{image_id}.qcow2.{secrets.token_hex(8)}.part"
            digest = hashlib.sha256()
            size = 0
            try:
                response = self.client.get_object(Bucket=self.config.bucket, Key=object_key)
                body = response["Body"]
                try:
                    with temporary.open("xb") as output:
                        while True:
                            chunk = body.read(_CHUNK)
                            if not chunk:
                                break
                            if size + len(chunk) > metadata["file_size_bytes"]:
                                raise S3RepositoryError("downloaded P2V QCOW2 exceeds its declared size")
                            output.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                        output.flush()
                        os.fsync(output.fileno())
                finally:
                    body.close()
                if size != metadata["file_size_bytes"] or digest.hexdigest() != metadata["qcow2_sha256"]:
                    raise S3RepositoryError("downloaded QCOW2 failed size or SHA-256 verification")
                self._link_verified_file(
                    temporary, qcow2_path, expected_size=metadata["file_size_bytes"],
                    expected_sha256=metadata["qcow2_sha256"], description="P2V QCOW2",
                )
            except S3RepositoryError:
                raise
            except Exception as exc:
                raise S3RepositoryError(f"cannot download committed QCOW2 object: {exc}") from exc
            finally:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass

        if os.path.lexists(sidecar_path):
            self._require_regular_file(sidecar_path)
            if self._read_regular_file_bounded(sidecar_path, _P2V_METADATA_MAX_BYTES, "local P2V sidecar") != metadata_bytes:
                raise S3RepositoryError("local P2V sidecar destination contains different metadata")
        else:
            temporary_sidecar = root / f".{image_id}.p2v.{secrets.token_hex(8)}.part"
            try:
                with temporary_sidecar.open("xb") as output:
                    output.write(metadata_bytes)
                    output.flush()
                    os.fsync(output.fileno())
                self._link_verified_bytes(
                    temporary_sidecar, sidecar_path, metadata_bytes,
                    max_bytes=_P2V_METADATA_MAX_BYTES, description="local P2V sidecar",
                )
            except Exception as exc:
                raise S3RepositoryError(f"QCOW2 downloaded but local P2V sidecar commit failed: {exc}") from exc
            finally:
                try:
                    temporary_sidecar.unlink()
                except FileNotFoundError:
                    pass
        return sidecar_path

    def list_images(self) -> list[dict[str, Any]]:
        """Return only images whose manifest object exists and validates."""
        prefix = f"{self.prefix}/" if self.prefix else ""
        paginator = self.client.get_paginator("list_objects_v2")
        result = []
        try:
            pages = paginator.paginate(Bucket=self.config.bucket, Prefix=prefix)
            for page in pages:
                for item in page.get("Contents", []):
                    key = item.get("Key", "")
                    filename = key.rsplit("/", 1)[-1]
                    suffix = ".manifest.json"
                    if not filename.endswith(suffix):
                        continue
                    candidate_id = filename[:-len(suffix)]
                    # Ignore nested/noncanonical keys before fetching their
                    # bodies. Otherwise any object below the prefix ending in
                    # .manifest.json can force an unnecessary remote read.
                    if (not _IMAGE_ID.fullmatch(candidate_id)
                            or key != self._manifest_key(candidate_id)):
                        continue
                    try:
                        body = self.client.get_object(Bucket=self.config.bucket, Key=key)["Body"]
                        try:
                            manifest_bytes = self._read_body_bounded(body, MAX_MANIFEST_BYTES)
                            if len(manifest_bytes) > MAX_MANIFEST_BYTES:
                                raise S3RepositoryError(
                                    f"S3 manifest {key} exceeds the 1 MiB size limit"
                                )
                            manifest = ImageManifest.from_json(manifest_bytes.decode("utf-8"))
                        finally:
                            body.close()
                    except Exception as exc:
                        if isinstance(exc, S3RepositoryError):
                            raise
                        raise S3RepositoryError(f"cannot read S3 manifest {key}: {exc}") from exc
                    if manifest.image_id != candidate_id:
                        continue
                    complete = True
                    for artifact in manifest.artifacts:
                        head = self._head(self._artifact_key(manifest.image_id, artifact.filename))
                        if head is None:
                            complete = False
                            break
                        if (head.get("ContentLength") != artifact.size_bytes
                                or head.get("Metadata", {}).get("sha256") != artifact.sha256):
                            complete = False
                            break
                    if not complete:
                        continue
                    result.append({
                        "image_id": manifest.image_id,
                        "image_type": manifest.image_type,
                        "image_format": (
                            "bundle" if manifest.image_type == "disk"
                            and not any(artifact.role == "disk-image" for artifact in manifest.artifacts)
                            and any(artifact.role == "partition-image" for artifact in manifest.artifacts)
                            else next((artifact.format for artifact in manifest.artifacts
                                       if artifact.role in {"disk-image", "partition-image", "logical-volume-image"}), None)
                        ),
                        "source_size_bytes": manifest.source_size_bytes,
                        "artifact_bytes": sum(artifact.size_bytes for artifact in manifest.artifacts),
                        "logical_sector_size": manifest.logical_sector_size,
                        "encrypted": any(
                            artifact.encryption == "age" for artifact in manifest.artifacts
                        ),
                        "artifact_count": len(manifest.artifacts),
                    })
        except Exception as exc:
            if isinstance(exc, S3RepositoryError):
                raise
            raise S3RepositoryError(f"S3 image inventory failed: {exc}") from exc
        result.extend(self.list_p2v_images())
        return sorted(result, key=lambda item: item["image_id"])

    def download_image_set(
        self, image_id: str, destination: str | os.PathLike[str],
    ) -> Path:
        """Download and verify a committed image set into a private local directory."""
        if not isinstance(image_id, str) or not _IMAGE_ID.fullmatch(image_id):
            raise S3RepositoryError("image identifier is invalid")
        root = Path(destination)
        self._prepare_private_directory(root)
        manifest_key = self._manifest_key(image_id)
        try:
            response = self.client.get_object(Bucket=self.config.bucket, Key=manifest_key)
            body = response["Body"]
            try:
                manifest_bytes = self._read_body_bounded(body, MAX_MANIFEST_BYTES)
            finally:
                body.close()
            if len(manifest_bytes) > MAX_MANIFEST_BYTES:
                raise S3RepositoryError("remote image manifest exceeds the 1 MiB size limit")
            manifest = ImageManifest.from_json(manifest_bytes.decode("utf-8"))
        except Exception as exc:
            raise S3RepositoryError(f"committed image manifest is unavailable or invalid: {exc}") from exc
        if manifest.image_id != image_id:
            raise S3RepositoryError("remote manifest image identifier does not match its object key")

        for artifact in manifest.artifacts:
            final_path = root / artifact.filename
            if os.path.lexists(final_path):
                self._require_regular_file(final_path)
                size, digest = self._digest(final_path)
                if size == artifact.size_bytes and digest == artifact.sha256:
                    continue
                raise S3RepositoryError(f"local destination already contains a different artifact: {artifact.filename}")
            temporary = root / f".{artifact.filename}.{secrets.token_hex(8)}.part"
            digest = hashlib.sha256()
            size = 0
            try:
                response = self.client.get_object(
                    Bucket=self.config.bucket, Key=self._artifact_key(image_id, artifact.filename),
                )
                with temporary.open("xb") as output:
                    body = response["Body"]
                    try:
                        while True:
                            chunk = body.read(_CHUNK)
                            if not chunk:
                                break
                            if size + len(chunk) > artifact.size_bytes:
                                raise S3RepositoryError(
                                    f"downloaded artifact exceeds its manifest size: {artifact.filename}"
                                )
                            output.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                    finally:
                        body.close()
                    output.flush()
                    os.fsync(output.fileno())
                if size != artifact.size_bytes or digest.hexdigest() != artifact.sha256:
                    raise S3RepositoryError(f"downloaded artifact failed integrity verification: {artifact.filename}")
                self._link_verified_file(
                    temporary, final_path, expected_size=artifact.size_bytes,
                    expected_sha256=artifact.sha256, description=f"artifact {artifact.filename}",
                )
            except S3RepositoryError:
                raise
            except Exception as exc:
                raise S3RepositoryError(f"cannot download artifact {artifact.filename}: {exc}") from exc
            finally:
                try:
                    temporary.unlink()
                except FileNotFoundError:
                    pass

        manifest_path = root / f"{image_id}.manifest.json"
        try:
            with manifest_path.open("xb") as output:
                output.write(manifest_bytes)
                output.flush()
                os.fsync(output.fileno())
        except FileExistsError:
            self._require_regular_file(manifest_path)
            try:
                existing_bytes = self._read_regular_file_bounded(
                    manifest_path, MAX_MANIFEST_BYTES, "local image manifest",
                )
                existing = ImageManifest.from_json(existing_bytes.decode("utf-8"))
            except Exception as exc:
                raise S3RepositoryError(
                    "local manifest destination already contains invalid metadata"
                ) from exc
            # Matching image_id is not enough: a stale manifest can describe
            # different artifacts, geometry, encryption or hashes. Never
            # report a successful download while returning metadata other
            # than the exact remote commit marker whose payloads were checked.
            if existing.image_id != image_id or existing_bytes != manifest_bytes:
                raise S3RepositoryError(
                    "local manifest destination contains different image metadata"
                )
        return manifest_path
