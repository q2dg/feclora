"""Stable block-device identity selectors shared by unattended restore paths.

Local restore profiles are intentionally not supported: Feclora is a
non-persistent Live system and unattended execution is driven by HTTP answers.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class RestoreProfileError(ValueError):
    """A restore preflight or target identity check failed."""


@dataclass(frozen=True)
class RestoreTargetSelector:
    """Stable physical-device identity; /dev names are intentionally excluded."""

    wwn: str | None = None
    serial: str | None = None
    partuuid: str | None = None

    def __post_init__(self) -> None:
        if self.wwn is None and self.serial is None:
            raise RestoreProfileError("target selector requires a WWN, serial number, or both")
        for field, value in (("target.wwn", self.wwn), ("target.serial", self.serial),
                             ("target.partuuid", self.partuuid)):
            if value is not None and (
                not isinstance(value, str) or not value or len(value) > 256
                or value != value.strip() or any(ord(char) < 32 for char in value)
            ):
                raise RestoreProfileError(f"{field} is invalid")

    def matches(self, device: dict[str, Any]) -> bool:
        if not isinstance(device, dict):
            return False
        if self.wwn is not None:
            actual = device.get("wwn")
            if not isinstance(actual, str) or actual.strip().lower() != self.wwn.lower():
                return False
        if self.serial is not None:
            actual = device.get("serial")
            if not isinstance(actual, str) or actual.strip() != self.serial:
                return False
        if self.partuuid is not None:
            actual = device.get("partuuid")
            if not isinstance(actual, str) or actual.strip().lower() != self.partuuid.lower():
                return False
        return True

    def to_dict(self) -> dict[str, str | None]:
        return {"wwn": self.wwn, "serial": self.serial, "partuuid": self.partuuid}
