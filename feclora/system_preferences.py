"""Safe, allowlisted Live keyboard-layout management."""
from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any


# IDs are stable UI values; values are kbd(1) keymap names shipped by Fedora.
KEYMAPS = {
    "us": "us",
    "us-intl": "us-acentos",
    "es": "es",
    "ca": "es",
    "gl": "es",
    "eu": "es",
    "fr": "fr",
    "de": "de",
    "it": "it",
    "pt": "pt-latin1",
    "pt_BR": "br-abnt2",
    "br": "br-abnt2",
    "pl": "pl",
    "nl": "nl",
    "kr": "kr",
    "gr": "gr",
    "cz": "cz-us-qwertz",
    "se": "sv-latin1",
    "fi": "fi",
    "hu": "hu",
    "bg": "bg_bds-utf8",
    "no": "no",
    "ru": "ru",
    "tr": "trq",
    "ar": "ara",
    "ja": "jp106",
    "zh": "us",
}
VCONSOLE_CONFIG = Path("/etc/vconsole.conf")
RUNTIME_DIRECTORY = Path("/run/feclora")
WESTON_CONFIG = RUNTIME_DIRECTORY / "weston.ini"
SESSION_STATE = RUNTIME_DIRECTORY / "session.json"
XKB_LAYOUTS = {
    "us": ("us", ""),
    "us-intl": ("us", "intl"),
    "es": ("es", ""),
    "ca": ("es", "cat"),
    "gl": ("es", ""),
    "eu": ("es", ""),
    "fr": ("fr", ""),
    "de": ("de", ""),
    "it": ("it", ""),
    "pt": ("pt", ""),
    "pt_BR": ("br", "abnt2"),
    "br": ("br", "abnt2"),
    "pl": ("pl", ""),
    "nl": ("nl", ""),
    "kr": ("kr", ""),
    "gr": ("gr", ""),
    "cz": ("cz", ""),
    "se": ("se", ""),
    "fi": ("fi", ""),
    "hu": ("hu", ""),
    "bg": ("bg", ""),
    "no": ("no", ""),
    "ru": ("ru", ""),
    "tr": ("tr", ""),
    "ar": ("ara", ""),
    "ja": ("jp", ""),
    "zh": ("us", ""),
}
SUPPORTED_LANGUAGES = {
    "en", "es", "ca", "gl", "eu", "fr", "de", "it", "pt", "pt_BR",
    "zh_CN", "pl", "nl", "ko", "el", "cs", "sv", "fi", "hu", "bg",
    "nb_NO", "ru", "tr", "ar", "ja",
}

class KeyboardLayoutError(RuntimeError):
    """A keyboard layout could not be safely read or applied."""


def _read_keymap() -> str:
    try:
        info = os.lstat(VCONSOLE_CONFIG)
    except FileNotFoundError:
        return "us"
    except OSError as exc:
        raise KeyboardLayoutError(f"cannot inspect virtual-console configuration: {exc}") from exc
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or info.st_uid != 0 or info.st_size > 4096):
        raise KeyboardLayoutError("virtual-console configuration is not a safe root-owned regular file")
    try:
        content = VCONSOLE_CONFIG.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise KeyboardLayoutError(f"cannot read virtual-console configuration: {exc}") from exc
    for line in content.splitlines():
        match = re.fullmatch(r'\s*KEYMAP\s*=\s*"?([A-Za-z0-9_-]{1,32})"?\s*', line)
        if match:
            return match.group(1)
    return "us"


def _read_session_state() -> dict[str, Any]:
    import json
    try:
        info = os.lstat(SESSION_STATE)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise KeyboardLayoutError(f"cannot inspect Live session preferences: {exc}") from exc
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o022 or info.st_size > 4096):
        raise KeyboardLayoutError("Live session preferences are not a safe root-owned regular file")
    try:
        value = json.loads(SESSION_STATE.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise KeyboardLayoutError(f"cannot read Live session preferences: {exc}") from exc
    if not isinstance(value, dict):
        raise KeyboardLayoutError("Live session preferences have an invalid format")
    return value


def get_keyboard_layout() -> dict[str, Any]:
    session = _read_session_state()
    selected = session.get("layout")
    if isinstance(selected, str) and selected in KEYMAPS:
        return {"layout": selected, "keymap": KEYMAPS[selected], "supported": sorted(KEYMAPS)}
    keymap = _read_keymap()
    selected = next((name for name, value in KEYMAPS.items() if value == keymap), None)
    return {"layout": selected or keymap, "keymap": keymap, "supported": sorted(KEYMAPS)}



def set_keyboard_layout(params: dict[str, Any], *, runner=None) -> dict[str, Any]:
    if set(params) != {"layout"}:
        raise KeyboardLayoutError("set_keyboard_layout requires exactly layout")
    layout = params["layout"]
    if not isinstance(layout, str) or layout not in KEYMAPS:
        raise KeyboardLayoutError("keyboard layout is not in the supported allowlist")
    keymap = KEYMAPS[layout]
    run = runner or subprocess.run
    try:
        result = run(
            ["/usr/bin/loadkeys", keymap],
            stdin=subprocess.DEVNULL, capture_output=True,
            text=True, check=False, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise KeyboardLayoutError(f"could not apply keyboard layout {layout}: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip()[:256]
        raise KeyboardLayoutError(f"could not apply keyboard layout {layout}: {detail}")
    return {
        "layout": layout,
        "keymap": keymap,
        "applied": True,
        "scope": "Linux virtual consoles (TTY) only",
        "wayland_applied": False,
        "wayland_note": "The Weston/Wayland graphical keyboard layout is unchanged.",
        "persistent": False,
    }



def configure_wayland_keyboard(params: dict[str, Any], *, runner=None) -> dict[str, Any]:
    """Stage an ephemeral Weston XKB map and request a controlled kiosk restart."""
    import json
    if set(params) != {"layout", "language"}:
        raise KeyboardLayoutError("configure_wayland_keyboard requires exactly layout and language")
    layout = params["layout"]
    language = params["language"]
    if not isinstance(layout, str) or layout not in XKB_LAYOUTS or layout not in KEYMAPS:
        raise KeyboardLayoutError("keyboard layout is not in the supported XKB allowlist")
    if not isinstance(language, str) or language not in SUPPORTED_LANGUAGES:
        raise KeyboardLayoutError("interface language is not supported")
    xkb_layout, xkb_variant = XKB_LAYOUTS[layout]
    keymap = KEYMAPS[layout]
    run = runner or subprocess.run

    try:
        RUNTIME_DIRECTORY.mkdir(mode=0o755, parents=False, exist_ok=True)
        directory_info = os.lstat(RUNTIME_DIRECTORY)
    except OSError as exc:
        raise KeyboardLayoutError(f"cannot prepare ephemeral Weston configuration: {exc}") from exc
    if (not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid != 0
            or directory_info.st_mode & 0o022):
        raise KeyboardLayoutError("Weston runtime directory is not a safe root-owned directory")

    try:
        result = run(
            ["/usr/bin/loadkeys", keymap],
            stdin=subprocess.DEVNULL, capture_output=True,
            text=True, check=False, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise KeyboardLayoutError(f"could not apply virtual-console keyboard layout: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "command failed").strip()[:256]
        raise KeyboardLayoutError(f"could not apply virtual-console keyboard layout: {detail}")

    lines = ["[keyboard]", "keymap_model=pc105", f"keymap_layout={xkb_layout}"]
    if xkb_variant:
        lines.append(f"keymap_variant={xkb_variant}")
    weston_config = "\n".join(lines) + "\n"
    session_state = json.dumps(
        {"schema_version": 1, "layout": layout, "language": language},
        sort_keys=True, separators=(",", ":"),
    ) + "\n"

    def atomic_write(path: Path, content: str) -> None:
        temporary = RUNTIME_DIRECTORY / (path.name + ".new")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o644)
        try:
            os.fchmod(fd, 0o644)
            os.fchown(fd, 0, 0)
            with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(fd)
        os.replace(temporary, path)

    try:
        atomic_write(WESTON_CONFIG, weston_config)
        atomic_write(SESSION_STATE, session_state)
    except OSError as exc:
        raise KeyboardLayoutError(f"cannot write ephemeral Weston session configuration: {exc}") from exc

    try:
        restarted = run(
            ["/usr/bin/systemctl", "start", "--no-block", "feclora-gtk-restart.service"],
            stdin=subprocess.DEVNULL, capture_output=True,
            text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise KeyboardLayoutError(f"could not request the Weston session restart: {exc}") from exc
    if restarted.returncode != 0:
        detail = (restarted.stderr or restarted.stdout or "systemd rejected the restart").strip()[:256]
        raise KeyboardLayoutError(f"could not request the Weston session restart: {detail}")
    return {
        "requested": True,
        "layout": layout,
        "language": language,
        "xkb_layout": xkb_layout,
        "xkb_variant": xkb_variant,
        "wayland_configured": True,
        "wayland_applied": False,
        "restart_requested": True,
        "persistent": False,
    }
