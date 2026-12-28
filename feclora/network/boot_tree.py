"""Stage the Fedora Live kernel, initramfs and squashfs for iPXE HTTP boot."""
from __future__ import annotations

import fcntl
import hashlib
import ipaddress
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path


class LiveBootAssetError(RuntimeError):
    """The current Live media does not contain a safe PXE boot payload."""


@contextmanager
def _boot_tree_lock(root: Path):
    """Serialize unattended iPXE script publication, revocation and cleanup."""
    lock_path = root / ".boot-tree.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        raise LiveBootAssetError(f"cannot open PXE boot-tree lock: {exc}") from exc
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise LiveBootAssetError("PXE boot-tree lock is unsafe")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    except OSError as exc:
        raise LiveBootAssetError(f"cannot lock PXE boot tree: {exc}") from exc
    finally:
        os.close(fd)


def _digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            value.update(chunk)
    return value.hexdigest()


def _publish_readonly(source: Path, destination: Path) -> None:
    try:
        source_info = source.lstat()
    except OSError as exc:
        raise LiveBootAssetError(f"cannot inspect Live boot source {source}: {exc}") from exc
    if not stat.S_ISREG(source_info.st_mode):
        raise LiveBootAssetError(f"Live boot source is not a regular file: {source}")
    destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        try:
            dest_info = destination.lstat()
        except OSError as exc:
            raise LiveBootAssetError(f"cannot inspect existing boot asset {destination}: {exc}") from exc
        if not stat.S_ISREG(dest_info.st_mode) or _digest(source) != _digest(destination):
            raise LiveBootAssetError(f"refusing to replace a different or non-regular boot asset: {destination}")
        os.chmod(destination, 0o444)
        return
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
            shutil.copyfileobj(input_file, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, 0o444)
        os.link(temporary, destination)
        os.unlink(temporary)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise LiveBootAssetError(f"cannot stage Live boot asset {destination}: {exc}") from exc


def render_ipxe_script(address: str, http_port: int = 8080) -> str:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError as exc:
        raise LiveBootAssetError("PXE boot address must be IPv4") from exc
    if parsed.version != 4 or parsed.is_unspecified or parsed.is_loopback or parsed.is_multicast:
        raise LiveBootAssetError("PXE boot address must be usable unicast IPv4")
    if isinstance(http_port, bool) or not isinstance(http_port, int) or not 1 <= http_port <= 65535:
        raise LiveBootAssetError("PXE HTTP port is invalid")
    base = f"http://{parsed}:{http_port}/live"
    # PXE is only an alternative way to start the exact Feclora Live image.
    # Deployment selection happens after the normal Live GTK interface starts.
    return (
        "#!ipxe\n"
        "dhcp\n"
        f"kernel {base}/vmlinuz root=live:{base}/squashfs.img ro rd.live.image "
        "ip=dhcp rd.neednet=1 feclora.pxe_mode=interactive\n"
        f"initrd {base}/initrd.img\n"
        "boot\n"
    )


def _answer_job_id(job_id: str) -> str:
    import uuid
    try:
        canonical = str(uuid.UUID(job_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise LiveBootAssetError("unattended PXE answer job ID must be a UUID") from exc
    if canonical != job_id:
        raise LiveBootAssetError("unattended PXE answer job ID must use canonical UUID notation")
    return canonical


def render_unattended_answer_ipxe_script(
    address: str,
    job_id: str,
    answer_url: str,
    http_port: int = 8080,
) -> str:
    """Render the per-job boot script served only after MAC admission."""
    from urllib.parse import urlsplit

    try:
        parsed = ipaddress.ip_address(address)
    except ValueError as exc:
        raise LiveBootAssetError("PXE boot address must be IPv4") from exc
    if parsed.version != 4 or parsed.is_unspecified or parsed.is_loopback or parsed.is_multicast:
        raise LiveBootAssetError("PXE boot address must be usable unicast IPv4")
    if isinstance(http_port, bool) or not isinstance(http_port, int) or not 1 <= http_port <= 65535:
        raise LiveBootAssetError("PXE HTTP port is invalid")
    canonical_job_id = _answer_job_id(job_id)
    expected_answer = f"http://{parsed}:{http_port}/answers/{canonical_job_id}/answer.json"
    if answer_url != expected_answer:
        raise LiveBootAssetError("PXE answer URL must match this Server, port and canonical job UUID")
    parsed_url = urlsplit(answer_url)
    if (parsed_url.scheme != "http" or parsed_url.username is not None
            or parsed_url.password is not None or parsed_url.query or parsed_url.fragment):
        raise LiveBootAssetError("PXE answer URL is not a plain Caddy answer URL")
    live_base = f"http://{parsed}:{http_port}/live"
    return (
        "#!ipxe\n"
        f"kernel {live_base}/vmlinuz root=live:{live_base}/squashfs.img ro rd.live.image "
        f"ip=dhcp rd.neednet=1 feclora.pxe_mode=unattended-answer "
        f"feclora.pxe_job_id={canonical_job_id} "
        "feclora.pxe_client_mac=${net0/mac} "
        f"feclora.pxe_answer_url={answer_url}\n"
        f"initrd {live_base}/initrd.img\n"
        "boot\n"
    )


def render_unattended_answer_admission_ipxe_script(
    address: str, http_port: int = 8080,
) -> str:
    """Ask the Server to register this iPXE client's MAC before booting."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError as exc:
        raise LiveBootAssetError("PXE boot address must be IPv4") from exc
    if parsed.version != 4 or parsed.is_unspecified or parsed.is_loopback or parsed.is_multicast:
        raise LiveBootAssetError("PXE boot address must be usable unicast IPv4")
    if isinstance(http_port, bool) or not isinstance(http_port, int) or not 1 <= http_port <= 65535:
        raise LiveBootAssetError("PXE HTTP port is invalid")
    admission_url = f"http://{parsed}:{http_port}/pxe/admit/${{net0/mac}}"
    return (
        "#!ipxe\n"
        "dhcp\n"
        f"chain {admission_url} || goto admission_denied\n"
        "exit\n"
        ":admission_denied\n"
        "echo PXE Server refused this client or its admission window has closed.\n"
        "shell\n"
    )



def _safe_http_root(http_root: str) -> Path:
    root = Path(http_root)
    try:
        info = root.lstat()
    except OSError as exc:
        raise LiveBootAssetError(f"PXE HTTP root is unavailable: {exc}") from exc
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o022
            or info.st_mode & 0o005 != 0o005):
        raise LiveBootAssetError("PXE HTTP root must be owned by the publisher and not group/other-writable")
    return root


def publish_unattended_answer_ipxe_script(
    http_root: str,
    address: str,
    job_id: str,
    answer_url: str,
    http_port: int = 8080,
) -> str:
    """Publish the admission wrapper and the protected-by-admission boot script."""
    target_root = _safe_http_root(http_root)
    with _boot_tree_lock(target_root):
        boot_content = render_unattended_answer_ipxe_script(address, job_id, answer_url, http_port)
        wrapper_content = render_unattended_answer_admission_ipxe_script(address, http_port)
        created: list[Path] = []
        try:
            for name, content in (
                ("unattended-answer-boot.ipxe", boot_content),
                ("unattended-answer.ipxe", wrapper_content),
            ):
                destination = target_root / name
                if os.path.lexists(destination):
                    existing = destination.lstat()
                    if (not stat.S_ISREG(existing.st_mode) or stat.S_ISLNK(existing.st_mode)
                            or existing.st_uid != os.geteuid() or existing.st_mode & 0o022):
                        raise LiveBootAssetError(f"refusing to replace an unsafe {name}")
                    try:
                        current = destination.read_text(encoding="utf-8")
                    except (OSError, UnicodeError) as exc:
                        raise LiveBootAssetError(f"cannot inspect existing {name}: {exc}") from exc
                    if current != content:
                        raise LiveBootAssetError(f"a different unattended PXE job is already published in {name}")
                    continue
                fd, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=target_root)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as output:
                        output.write(content)
                        output.flush()
                        os.fsync(output.fileno())
                    os.chmod(temporary, 0o444)
                    try:
                        os.link(temporary, destination)
                    except FileExistsError as exc:
                        raise LiveBootAssetError(f"another unattended PXE job was published concurrently in {name}") from exc
                    created.append(destination)
                finally:
                    try:
                        os.unlink(temporary)
                    except FileNotFoundError:
                        pass
            directory_fd = os.open(target_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except Exception:
            # Remove only files created by this call; pre-existing identical files
            # are not ours to roll back.
            for path in created:
                try:
                    if path.name in {"unattended-answer-boot.ipxe", "unattended-answer.ipxe"}:
                        path.unlink()
                except OSError:
                    pass
            raise
        return str(target_root / "unattended-answer.ipxe")


def revoke_unattended_answer_ipxe_script(http_root: str, job_id: str) -> bool:
    """Remove both answer scripts only when both belong to the selected job."""
    target_root = _safe_http_root(http_root)
    with _boot_tree_lock(target_root):
        canonical_job_id = _answer_job_id(job_id)
        wrapper = target_root / "unattended-answer.ipxe"
        boot = target_root / "unattended-answer-boot.ipxe"
        if not wrapper.exists() and not boot.exists():
            return False
        contents = {}
        for path in (wrapper, boot):
            try:
                info = path.lstat()
            except FileNotFoundError:
                raise LiveBootAssetError("unattended answer script pair is incomplete; refusing partial revocation")
            if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or info.st_mode & 0o022 or info.st_size > 8192):
                raise LiveBootAssetError("unattended answer boot script is not a safe regular file")
            try:
                contents[path.name] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise LiveBootAssetError(f"cannot read unattended answer boot script: {exc}") from exc
        boot_content = contents["unattended-answer-boot.ipxe"]
        wrapper_content = contents["unattended-answer.ipxe"]
        if (boot_content.count(f"feclora.pxe_job_id={canonical_job_id}") != 1
                or f"/answers/{canonical_job_id}/answer.json" not in boot_content
                or not wrapper_content.startswith("#!ipxe\n")
                or "/pxe/admit/${net0/mac}" not in wrapper_content):
            raise LiveBootAssetError("unattended answer boot scripts belong to a different job; refusing to revoke them")
        wrapper.unlink()
        boot.unlink()
        directory_fd = os.open(target_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return True


def clear_stale_unattended_ipxe_script(http_root: str) -> bool:
    """Remove stale legacy and answer-specific handoff scripts before PXE starts."""
    target_root = _safe_http_root(http_root)
    with _boot_tree_lock(target_root):
        removed = False
        for name in ("unattended.ipxe", "unattended-answer.ipxe", "unattended-answer-boot.ipxe"):
            destination = target_root / name
            try:
                info = destination.lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise LiveBootAssetError(f"cannot inspect stale unattended PXE script: {exc}") from exc
            if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or info.st_mode & 0o022 or info.st_size > 8192):
                raise LiveBootAssetError(f"stale unattended PXE script {name} is not a safe regular file")
            destination.unlink()
            removed = True
        if removed:
            directory_fd = os.open(target_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return removed


def stage_live_boot_assets(
    live_root: str,
    http_root: str,
    *,
    address: str,
    http_port: int = 8080,
) -> dict[str, str]:
    """Publish kernel/initramfs/squashfs from mounted Fedora Live media."""
    source_root = Path(live_root)
    if source_root.is_symlink() or not source_root.is_dir():
        raise LiveBootAssetError("Live media root must be a real mounted directory")
    target_root = Path(http_root)
    target_root.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    if target_root.parent.is_symlink() or not target_root.parent.is_dir():
        raise LiveBootAssetError("HTTP parent root must be a real directory")
    os.chmod(target_root.parent, 0o755)
    target_root.mkdir(mode=0o755, parents=True, exist_ok=True)
    if target_root.is_symlink() or not target_root.is_dir():
        raise LiveBootAssetError("HTTP root must be a real directory")
    os.chmod(target_root, 0o755)
    live_target = target_root / "live"
    live_target.mkdir(mode=0o755, exist_ok=True)
    if live_target.is_symlink() or not live_target.is_dir():
        raise LiveBootAssetError("HTTP live payload directory must be a real directory")
    os.chmod(live_target, 0o755)
    sources = {
        "vmlinuz": source_root / "images" / "pxeboot" / "vmlinuz",
        "initrd.img": source_root / "images" / "pxeboot" / "initrd.img",
        "squashfs.img": source_root / "LiveOS" / "squashfs.img",
    }
    staged: dict[str, str] = {}
    for name, source in sources.items():
        destination = target_root / "live" / name
        _publish_readonly(source, destination)
        staged[name] = str(destination)
    interactive_script = render_ipxe_script(address, http_port)
    wrapper_script = render_unattended_answer_admission_ipxe_script(address, http_port)

    def publish_script(name: str, content: str, legacy_content: str | None = None) -> Path:
        destination = target_root / name
        if os.path.lexists(destination):
            info = destination.lstat()
            if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                    or info.st_uid != os.geteuid() or info.st_mode & 0o022):
                raise LiveBootAssetError(f"refusing to replace an unsafe {name}")
            existing = destination.read_text(encoding="utf-8")
            if existing == content:
                os.chmod(destination, 0o444)
                return destination
            if legacy_content is None or existing != legacy_content:
                raise LiveBootAssetError(f"refusing to replace a different or non-regular {name}")
        fd, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=target_root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temporary, 0o444)
            os.replace(temporary, destination)
        except OSError as exc:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise LiveBootAssetError(f"cannot stage iPXE script {name}: {exc}") from exc
        return destination

    interactive_path = publish_script("interactive.ipxe", interactive_script)
    script_path = publish_script("boot.ipxe", wrapper_script, legacy_content=interactive_script)
    staged["interactive.ipxe"] = str(interactive_path)
    staged["boot.ipxe"] = str(script_path)
    return staged
