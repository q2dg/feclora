import io
import json
import subprocess

from feclora.storage import disk_bundle_capture as bundle
from feclora.storage.artifact_writer import write_artifact


def test_disk_bundle_capture_publishes_manifest_last(tmp_path, monkeypatch):
    geometry = {"blockdevices": [{"size": "4096", "log-sec": "512", "pttype": "dos"}]}
    tree = {"blockdevices": [{
        "name": "/dev/fake",
        "type": "disk",
        "children": [{
            "name": "/dev/fake1", "type": "part", "partn": 1,
            "fstype": None, "parttype": "83", "partuuid": None, "label": None,
        }],
    }]}
    table = "label: dos\nunit: sectors\n/dev/fake1 : start=1, size=2, type=83\n"

    def runner(command, **kwargs):
        if "SIZE,LOG-SEC,PTTYPE" in command:
            output = json.dumps(geometry)
        elif command[-2:] == ["--dump", "/dev/fake"]:
            output = table
        else:
            output = json.dumps(tree)
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

    monkeypatch.setattr(bundle, "capture_partition", lambda source, fs, repo, filename, pid, *args, **kwargs:
        write_artifact(repo, filename, io.BytesIO(b"P" * 1024),
                       role="partition-image", image_format="raw", partition_id=pid))

    def raw_range(source, offset, length, repo, filename, **kwargs):
        return write_artifact(repo, filename, io.BytesIO(b"R" * length),
                              role="boot-area", image_format="raw",
                              source_offset_bytes=offset, source_length_bytes=length)

    monkeypatch.setattr(bundle, "capture_raw_disk_range", raw_range)

    manifest = bundle.capture_disk_bundle(
        "/dev/fake", "test-bundle", tmp_path,
        executables={"lsblk": "lsblk", "sfdisk": "sfdisk", "dd": "dd"},
        runner=runner, device_validator=lambda _path: True,
        source_safety_check=lambda _path: None, effective_uid=lambda: 0,
    )

    assert manifest.image_type == "disk"
    assert len(manifest.partitions) == 1
    assert {item.role for item in manifest.artifacts} == {
        "partition-table", "partition-image", "boot-area"
    }
    assert (tmp_path / "test-bundle.manifest.json").is_file()
    assert not list(tmp_path.glob(".feclora-disk-bundle-*"))
