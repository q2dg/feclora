"""Capture exact RAW byte ranges for whole-disk partition bundles."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from typing import Callable, Mapping

from .artifact_writer import ArtifactWriteError, write_artifact
from .capture import _is_block_device
from .image_manifest import ImageArtifact
from .privilege import PrivilegeError, privileged_argv
from .process_control import stop_process
from .source_safety import SourceSafetyError, check_capture_source_safe


class RawRangeCaptureError(RuntimeError):
    """A raw source range could not be captured exactly."""


class _BoundedReader:
    def __init__(self, stream, limit: int, progress_callback=None):
        self.stream = stream
        self.limit = limit
        self.bytes_read = 0
        self.progress_callback = progress_callback

    def read(self, size=-1):
        remaining = self.limit - self.bytes_read
        if remaining <= 0:
            return b""
        chunk = self.stream.read(min(size, remaining) if size >= 0 else remaining)
        self.bytes_read += len(chunk)
        if chunk and self.progress_callback is not None:
            self.progress_callback(self.bytes_read, self.limit)
        return chunk


def capture_raw_disk_range(
    source_path: str,
    source_offset_bytes: int,
    source_length_bytes: int,
    repository: str | os.PathLike[str],
    filename: str,
    *,
    executables: Mapping[str, str | None] | None = None,
    device_validator: Callable[[str], bool] | None = None,
    popen_factory: Callable[..., subprocess.Popen] | None = None,
    source_safety_check: Callable[[str], None] | None = None,
    effective_uid: Callable[[], int] | None = None,
    progress_callback: Callable[[int, int | None], None] | None = None,
    compression: str = "none",
    compression_level: int | None = None,
) -> ImageArtifact:
    """Capture a bounded byte range as a boot-area RAW artifact.

    GNU dd's byte-granularity flags avoid sector-rounding and preserve the
    exact byte offsets recorded in the manifest.
    """
    for name, value, minimum in (
        ("source_offset_bytes", source_offset_bytes, 0),
        ("source_length_bytes", source_length_bytes, 1),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise RawRangeCaptureError(f"{name} must be an integer >= {minimum}")
    validator = device_validator or _is_block_device
    if not validator(source_path):
        raise RawRangeCaptureError(f"source is not an accessible block device: {source_path}")
    initial_device_number = os.stat(source_path).st_rdev if device_validator is None else None
    safety_check = source_safety_check or check_capture_source_safe
    try:
        safety_check(source_path)
    except SourceSafetyError as exc:
        raise RawRangeCaptureError(f"unsafe capture source: {exc}") from exc

    available = executables or {}
    dd = available.get("dd") or (shutil.which("dd") if executables is None else None)
    if not dd:
        raise RawRangeCaptureError("dd is required for raw byte-range capture")
    repo = os.fspath(repository)
    try:
        info = os.lstat(repo)
    except OSError as exc:
        raise RawRangeCaptureError("artifact repository is unavailable") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise RawRangeCaptureError("artifact repository must be a real directory")

    process = None
    published_path = os.path.join(repo, filename)
    published_identity = None
    succeeded = False
    stderr = tempfile.TemporaryFile(mode="w+b")
    try:
        try:
            safety_check(source_path)
        except SourceSafetyError as exc:
            raise RawRangeCaptureError(f"source became unsafe before range capture: {exc}") from exc
        if initial_device_number is not None and os.stat(source_path).st_rdev != initial_device_number:
            raise RawRangeCaptureError("block-device identity changed before range capture")
        argv = [
            dd, f"if={source_path}", "bs=4M", "iflag=skip_bytes,count_bytes",
            f"skip={source_offset_bytes}", f"count={source_length_bytes}", "status=none",
        ]
        try:
            command = privileged_argv(argv, effective_uid=effective_uid)
            process = (popen_factory or subprocess.Popen)(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=stderr, close_fds=True,
            )
        except (OSError, PrivilegeError) as exc:
            raise RawRangeCaptureError(f"could not start dd for raw range: {exc}") from exc
        if process.stdout is None:
            raise RawRangeCaptureError("dd did not provide a stdout pipe")
        counted = _BoundedReader(process.stdout, source_length_bytes, progress_callback)
        try:
            artifact = write_artifact(
                repo, filename, counted, role="boot-area", image_format="raw",
                source_offset_bytes=source_offset_bytes,
                source_length_bytes=source_length_bytes,
                compression=compression,
                compression_level=compression_level,
                compression_executable=(executables or {}).get(compression),
            )
        except ArtifactWriteError as exc:
            stop_process(process)
            raise RawRangeCaptureError(f"could not store raw range: {exc}") from exc
        finally:
            process.stdout.close()
        try:
            published = os.lstat(published_path)
        except OSError as exc:
            raise RawRangeCaptureError("dd output artifact was not published") from exc
        if not stat.S_ISREG(published.st_mode):
            raise RawRangeCaptureError("dd output artifact is not a regular file")
        published_identity = (published.st_dev, published.st_ino)
        return_code = process.wait()
        if return_code != 0:
            stderr.seek(0, os.SEEK_END)
            size = stderr.tell()
            stderr.seek(max(0, size - 8192))
            detail = stderr.read(8192).decode("utf-8", errors="replace").strip()
            raise RawRangeCaptureError(
                f"dd exited with status {return_code}" + (f": {detail}" if detail else "")
            )
        if counted.bytes_read != source_length_bytes:
            raise RawRangeCaptureError(
                f"raw range size mismatch: expected {source_length_bytes}, read {counted.bytes_read}"
            )
        succeeded = True
        return artifact
    except RawRangeCaptureError:
        raise
    except OSError as exc:
        raise RawRangeCaptureError(f"raw range capture failed: {exc}") from exc
    finally:
        stop_process(process)
        stderr.close()
        if not succeeded and published_identity is not None:
            try:
                current = os.lstat(published_path)
                if (current.st_dev, current.st_ino) == published_identity:
                    os.unlink(published_path)
            except OSError:
                pass
