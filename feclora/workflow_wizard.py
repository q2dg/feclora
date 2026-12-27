"""Shared progressive-step controller for GTK operator workflows.

The controller owns only step visibility and navigation state. Workflow-specific
validation and execution remain in the existing operation handlers.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any


class ProgressiveWizard:
    """Drive a sequence of GTK-like groups with one consistent stepper."""

    def __init__(
        self,
        groups: Mapping[str, Any],
        status: Any,
        back_button: Any,
        next_button: Any,
        translate: Callable[[str], str],
    ) -> None:
        self.groups = dict(groups)
        self.status = status
        self.back_button = back_button
        self.next_button = next_button
        self.translate = translate
        self.stages: tuple[tuple[str, ...], ...] = ()
        self.step = 0

    def configure(self, stages: Sequence[Sequence[str]], *, step: int = 0) -> None:
        normalized = tuple(tuple(stage) for stage in stages)
        if not normalized or any(not stage for stage in normalized):
            raise ValueError("A progressive wizard needs non-empty stages.")
        unknown = {name for stage in normalized for name in stage} - self.groups.keys()
        if unknown:
            raise KeyError(f"Unknown wizard groups: {', '.join(sorted(unknown))}")
        self.stages = normalized
        self.set_step(step)

    def set_step(self, step: int) -> None:
        if not self.stages:
            raise RuntimeError("Configure wizard stages before selecting a step.")
        self.step = max(0, min(int(step), len(self.stages) - 1))
        visible = set(self.stages[self.step])
        for name, group in self.groups.items():
            group.set_visible(name in visible)
        self.back_button.set_visible(self.step > 0)
        self.back_button.set_sensitive(self.step > 0)
        self.next_button.set_visible(self.step < len(self.stages) - 1)
        self.next_button.set_sensitive(self.step < len(self.stages) - 1)
        self.status.set_text(
            self.translate("remote_job_wizard_step_counter").format(
                step=self.step + 1, total=len(self.stages)
            )
        )

    def advance(self, validate: Callable[[], str | None] | None = None) -> bool:
        if validate is not None:
            message = validate()
            if message:
                self.status.set_text(message)
                return False
        if self.step >= len(self.stages) - 1:
            return False
        self.set_step(self.step + 1)
        return True

    def back(self) -> bool:
        if self.step <= 0:
            return False
        self.set_step(self.step - 1)
        return True
