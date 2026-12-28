"""GTK4 production frontend for Feclora's native Wayland kiosk.

The compositor is Weston DRM/KMS with kiosk-shell; no
X11 compatibility path or Cage-based launch path is supported.
"""
from __future__ import annotations

import base64
import gettext
import json
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any

# Fail closed: GDK must use the native Wayland backend only.
os.environ["GDK_BACKEND"] = "wayland"
os.environ["GSK_RENDERER"] = "cairo"
os.environ["GDK_DISABLE"] = "gl,egl,glx,vulkan,dmabuf"
os.environ.pop("DISPLAY", None)
os.environ.pop("XAUTHORITY", None)
if not os.environ.get("WAYLAND_DISPLAY"):
    raise RuntimeError(
        "Feclora GTK requires a native Wayland compositor: WAYLAND_DISPLAY is unset."
    )

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, GLib, Gio

from feclora.gtk_api import GtkAPIClient
from feclora.ui_catalog import KEYBOARD_LAYOUTS, UI_LANGUAGES, MESSAGES, PAGES, PAGE_MESSAGE_KEYS
from feclora.operation_catalog import CAPTURE_OPERATIONS
from feclora.operation_families import OPERATION_FAMILIES, family_for_operation, operations_for_family
from feclora.operation_plan import OperationPlanError, build_operation_plan, validate_clone_device_compatibility, validate_restore_target_compatibility
from feclora.workflow_wizard import ProgressiveWizard
from feclora.network.pxe_boot_request import PXEBootRequestError, parse_pxe_boot_request


def _read_boot_local_preferences() -> dict[str, str]:
    path = Path("/run/feclora/session.json")
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_size > 4096):
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        return {}
    languages = {code for _label, code in UI_LANGUAGES}
    layouts = {code for _label, code in KEYBOARD_LAYOUTS}
    result: dict[str, str] = {}
    if value.get("language") in languages:
        result["language"] = value["language"]
    if value.get("layout") in layouts:
        result["layout"] = value["layout"]
    return result


class FecloraGTK:
    def __init__(self, application: Adw.Application) -> None:
        self.application = application
        # These boot-local selections exist only in volatile /run. They bridge
        # the controlled Weston restart after Continue; a fresh Live boot has
        # no marker and must always show the language/keyboard welcome screen.
        boot_preferences = _read_boot_local_preferences()
        self.language = boot_preferences.get("language", "en")
        self._gettext = self._load_gettext(self.language)
        self.keyboard_layout = boot_preferences.get("layout", "us")
        self.keyboard_selection = self.keyboard_layout
        self._keyboard_selection_touched = False
        self._keyboard_preferences_loaded = False
        self._keyboard_layout_loading = False
        self.api = GtkAPIClient()
        self._pxe_handoff = self._read_interactive_pxe_handoff()
        self._pxe_enrollment_started = False
        self._pxe_handoff_wait_attempts = 0
        self.window = Adw.ApplicationWindow(application=application)
        self.toast_overlay = Adw.ToastOverlay()
        self.window.set_content(self.toast_overlay)
        self.window.set_title("Feclora")
        self.window.set_direction(Gtk.TextDirection.RTL if self.language == "ar" else Gtk.TextDirection.LTR)
        self.window.set_decorated(False)
        self.window.set_deletable(False)
        self.window.fullscreen()
        # Readiness means GTK completed a frame, not merely that the surface
        # was mapped. Subscribe before presenting the first window.
        self._boot_rendered = False
        self._boot_frame_clock_handler: int | None = None
        self.window.connect("map", self._on_window_map)
        self.window.connect("close-request", self._on_close_request)
        if {"language", "layout"}.issubset(boot_preferences):
            self._show_navigation()
        else:
            self._show_welcome()
        self.api.submit("get_keyboard_layout", on_success=self._accept_keyboard_layout, on_error=self._show_error)

    @staticmethod
    def _load_gettext(code: str) -> gettext.NullTranslations:
        locale_dir = Path(__file__).resolve().parent / "locale"
        return gettext.translation(
            "feclora", localedir=str(locale_dir), languages=[code], fallback=True
        )

    def tr(self, key: str) -> str:
        translated = self._gettext.gettext(key)
        if translated != key:
            return translated
        return MESSAGES.get(self.language, MESSAGES["en"]).get(key, MESSAGES["en"].get(key, key))

    @staticmethod
    def _read_interactive_pxe_handoff() -> dict[str, Any] | None:
        try:
            command_line = Path("/proc/cmdline").read_text(encoding="ascii")
        except OSError:
            return None
        if "feclora.pxe_mode=interactive" not in command_line:
            return None
        try:
            request = parse_pxe_boot_request(command_line)
        except PXEBootRequestError as exc:
            return {"error": str(exc)}
        if request.mode != "interactive" or request.job_id is None:
            return None
        if (not request.server_address or request.coordinator_port is None
                or not request.client_mac):
            return {"error": "interactive PXE boot is missing its coordinator endpoint or client MAC"}
        return {
            "host": request.server_address,
            "port": request.coordinator_port,
            "job_id": request.job_id,
            "client_mac": request.client_mac,
        }

    @staticmethod
    def _on_close_request(_window: Gtk.Window) -> bool:
        return True

    def _on_window_map(self, window: Gtk.Widget) -> None:
        if self._boot_rendered or self._boot_frame_clock_handler is not None:
            return
        frame_clock = window.get_frame_clock()
        if frame_clock is not None:
            self._boot_frame_clock_handler = frame_clock.connect(
                "after-paint", self._on_first_frame_painted
            )

    def _on_first_frame_painted(self, frame_clock: Any) -> None:
        if self._boot_rendered:
            return
        self._boot_rendered = True
        if self._boot_frame_clock_handler is not None:
            frame_clock.disconnect(self._boot_frame_clock_handler)
            self._boot_frame_clock_handler = None
        ready = Path("/run/feclora-gtk/ready")
        ready.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ready.write_text("rendered\n", encoding="ascii")

    def _show_error(self, error: Exception) -> None:
        message = f"{self.tr('apply_error')} {error}"
        if hasattr(self, "status"):
            self.status.set_text(message)
        if hasattr(self, "toast_overlay"):
            self.toast_overlay.add_toast(Adw.Toast.new(message))

    def _keyboard_selection_changed(self, dropdown: Gtk.DropDown, _param: Any) -> None:
        if self._keyboard_layout_loading:
            return
        index = dropdown.get_selected()
        if index < len(KEYBOARD_LAYOUTS):
            self.keyboard_selection = KEYBOARD_LAYOUTS[index][1]
            self._keyboard_selection_touched = True
            if hasattr(self, "continue_button"):
                self.continue_button.set_sensitive(True)

    def _accept_keyboard_layout(self, result: dict[str, Any]) -> None:
        layout = result.get("layout")
        values = [value for _label, value in KEYBOARD_LAYOUTS]
        self._keyboard_preferences_loaded = True
        if hasattr(self, "continue_button"):
            self.continue_button.set_sensitive(True)
        if layout in values:
            self.keyboard_layout = layout
            if not self._keyboard_selection_touched:
                self.keyboard_selection = layout
                if hasattr(self, "keyboard_dropdown"):
                    self._keyboard_layout_loading = True
                    try:
                        self.keyboard_dropdown.set_selected(values.index(layout))
                    finally:
                        self._keyboard_layout_loading = False

    @staticmethod
    def _box(orientation: Gtk.Orientation, spacing: int = 12) -> Gtk.Box:
        return Gtk.Box(orientation=orientation, spacing=spacing)

    def _present_content(self, content: Gtk.Widget, title: str, subtitle: str = "") -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.window_title = Adw.WindowTitle.new(title, subtitle)
        header.set_title_widget(self.window_title)
        self.home_button = getattr(self, "home_button", None)
        if self.home_button is None:
            self.home_button = Gtk.Button(label=self.tr("back_to_navigation"))
            self.home_button.connect("clicked", lambda _button: self._select_page(None, "overview"))
        self.home_button.set_visible(hasattr(self, "navigation_page_ids") and getattr(self, "_active_page", "overview") != "overview")
        header.pack_start(self.home_button)
        toolbar.add_top_bar(header)
        toolbar.set_content(content)
        self.toast_overlay.set_child(toolbar)

    def _show_welcome(self) -> None:
        self._welcome_generation = getattr(self, "_welcome_generation", 0) + 1
        root = self._box(Gtk.Orientation.VERTICAL, 18)
        root.set_halign(Gtk.Align.CENTER)
        root.set_valign(Gtk.Align.CENTER)
        root.set_margin_top(32)
        root.set_margin_bottom(32)
        root.set_margin_start(24)
        root.set_margin_end(24)

        title = Gtk.Label(label=self.tr("first_title"))
        title.add_css_class("title-1")
        root.append(title)
        tagline = Gtk.Label(label=self.tr("tagline"))
        tagline.set_wrap(True)
        tagline.set_justify(Gtk.Justification.CENTER)
        root.append(tagline)

        language_group = Adw.PreferencesGroup(title=self.tr("language_group_title"), description=self.tr("language_group_description"))
        root.append(language_group)
        self.language_dropdown = Gtk.DropDown.new_from_strings([label for label, _code in UI_LANGUAGES])
        self.language_dropdown.set_selected(next((i for i, (_label, code) in enumerate(UI_LANGUAGES) if code == self.language), 1))
        self.language_dropdown.set_valign(Gtk.Align.CENTER)
        self.language_dropdown.connect("notify::selected", self._language_changed)
        language_row = Adw.ActionRow(title=self.tr("language"))
        language_row.add_suffix(self.language_dropdown)
        language_row.set_activatable_widget(self.language_dropdown)
        language_group.add(language_row)

        keyboard_group = Adw.PreferencesGroup(title=self.tr("keyboard_group_title"), description=self.tr("keyboard_group_description"))
        root.append(keyboard_group)
        self.keyboard_dropdown = Gtk.DropDown.new_from_strings([label for label, _value in KEYBOARD_LAYOUTS])
        keyboard_values = [value for _label, value in KEYBOARD_LAYOUTS]
        self.keyboard_dropdown.set_selected(keyboard_values.index(self.keyboard_selection) if self.keyboard_selection in keyboard_values else 0)
        self.keyboard_dropdown.connect("notify::selected", self._keyboard_selection_changed)
        self.keyboard_dropdown.set_valign(Gtk.Align.CENTER)
        keyboard_row = Adw.ActionRow(title=self.tr("keyboard"))
        keyboard_row.add_suffix(self.keyboard_dropdown)
        keyboard_row.set_activatable_widget(self.keyboard_dropdown)
        keyboard_group.add(keyboard_row)

        self.status = Gtk.Label(label=self.tr("language_scope"), xalign=0)
        self.status.set_wrap(True)
        self.status.set_selectable(True)
        status_row = Adw.ActionRow(title=self.tr("configuration_status"))
        status_row.add_suffix(self.status)
        keyboard_group.add(status_row)

        actions_group = Adw.PreferencesGroup(title=self.tr("actions"))
        root.append(actions_group)
        self.continue_button = Gtk.Button(label=self.tr("continue"))
        self.continue_button.add_css_class("suggested-action")
        self.continue_button.set_sensitive(self._keyboard_preferences_loaded or self._keyboard_selection_touched)
        self.continue_button.connect("clicked", self._continue)
        continue_row = Adw.ActionRow(title=self.tr("save_continue"))
        continue_row.add_suffix(self.continue_button)
        continue_row.set_activatable_widget(self.continue_button)
        actions_group.add(continue_row)
        clamp = Adw.Clamp()
        clamp.set_maximum_size(680)
        clamp.set_child(root)
        self._present_content(clamp, "Feclora", self.tr("first_title"))
        self.window.present()
    def _language_changed(self, dropdown: Gtk.DropDown, _param: Any) -> None:
        index = dropdown.get_selected()
        if index < len(UI_LANGUAGES):
            if hasattr(self, "keyboard_dropdown"):
                keyboard_index = self.keyboard_dropdown.get_selected()
                if keyboard_index < len(KEYBOARD_LAYOUTS):
                    self.keyboard_selection = KEYBOARD_LAYOUTS[keyboard_index][1]
            self.language = UI_LANGUAGES[index][1]
            self._gettext = self._load_gettext(self.language)
            self.window.set_direction(Gtk.TextDirection.RTL if self.language == "ar" else Gtk.TextDirection.LTR)
            self._show_welcome()


    def _continue(self, _button: Gtk.Button) -> None:
        self._welcome_generation = getattr(self, "_welcome_generation", 0) + 1
        welcome_generation = self._welcome_generation
        index = self.keyboard_dropdown.get_selected()
        layout = KEYBOARD_LAYOUTS[index][1] if index < len(KEYBOARD_LAYOUTS) else "us"
        self.continue_button.set_sensitive(False)
        self.status.set_text(self.tr("applying_keyboard"))
        self.api.submit(
            "configure_wayland_keyboard",
            {"layout": layout, "language": self.language},
            on_success=lambda _result: self._welcome_configuration_applied(layout, welcome_generation),
            on_error=lambda error: self._welcome_configuration_failed(error, welcome_generation),
        )

    def _welcome_configuration_applied(self, layout: str, welcome_generation: int) -> None:
        if welcome_generation != self._welcome_generation:
            return
        self.keyboard_layout = layout
        self.keyboard_selection = layout
        self.status.set_text(self.tr("wayland_restart_requested"))
        self.continue_button.set_sensitive(False)
        self.toast_overlay.add_toast(Adw.Toast.new(self.tr("wayland_restart_requested")))

    def _welcome_configuration_failed(self, error: Exception, welcome_generation: int) -> None:
        if welcome_generation != self._welcome_generation:
            return
        self.continue_button.set_sensitive(True)
        self.status.set_text(f"{self.tr('apply_error')} {error}")

    def _show_navigation(self) -> None:
        content = self._box(Gtk.Orientation.VERTICAL, 16)
        content.set_hexpand(True)
        content.set_margin_top(24)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.set_margin_bottom(24)
        self.page_title = Gtk.Label(label=self.tr("overview"), xalign=0)
        self.page_title.add_css_class("title-1")
        content.append(self.page_title)
        self.page_description = Gtk.Label(label="", xalign=0)
        self.page_description.set_wrap(True)
        content.append(self.page_description)
        self.page_body = self._box(Gtk.Orientation.VERTICAL, 10)
        self.page_body.set_vexpand(True)
        page_scroller = Gtk.ScrolledWindow()
        page_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        page_scroller.set_vexpand(True)
        page_scroller.set_child(self.page_body)
        content.append(page_scroller)

        self.navigation_page_ids = [page_id for page_id, _label in PAGES]
        self._present_content(content, "Feclora", self.tr("overview"))
        self._select_page(None, "overview")
        if self._pxe_handoff is not None and not self._pxe_enrollment_started:
            self._pxe_enrollment_started = True
            GLib.idle_add(self._begin_interactive_pxe_enrollment)

    def _begin_interactive_pxe_enrollment(self) -> bool:
        handoff = self._pxe_handoff
        if handoff is None:
            return False
        if "error" in handoff:
            self.toast_overlay.add_toast(Adw.Toast.new(
                self.tr("pxe_handoff_invalid_prefix").format(error=handoff["error"])
            ))
            return False
        if self._pxe_handoff_wait_attempts == 0:
            self.toast_overlay.add_toast(Adw.Toast.new(
                self.tr("pxe_waiting_marker")
            ))
        self.api.submit(
            "pxe_client_enrollment_status", {},
            on_success=self._accept_interactive_pxe_marker,
            on_error=self._show_error,
        )
        return False

    def _accept_interactive_pxe_marker(self, status: dict[str, Any]) -> None:
        handoff = self._pxe_handoff
        if not isinstance(status, dict) or not status.get("job_id"):
            self._pxe_handoff_wait_attempts += 1
            if self._pxe_handoff_wait_attempts <= 30:
                GLib.timeout_add_seconds(1, self._begin_interactive_pxe_enrollment)
                return
            self._show_error(RuntimeError(self.tr("pxe_handoff_marker_missing")))
            return
        if status.get("job_id") != handoff["job_id"]:
            self._show_error(RuntimeError(self.tr("pxe_handoff_job_mismatch")))
            return
        if not status.get("pending"):
            self.toast_overlay.add_toast(Adw.Toast.new(
                self.tr("pxe_handoff_terminal").format(phase=status.get("phase", "unknown"))
            ))
            return
        handoff.update({
            "host": status["host"], "port": status["port"],
            "client_mac": status["client_mac"],
        })
        self.api.submit(
            "inspect_remote_job",
            {"host": handoff["host"], "job_id": handoff["job_id"], "port": handoff["port"]},
            on_success=lambda result: self._load_interactive_pxe_choices(handoff, result),
            on_error=self._show_error,
        )

    def _load_interactive_pxe_choices(
        self, handoff: dict[str, Any], inspection: dict[str, Any],
    ) -> None:
        job = inspection.get("job") if isinstance(inspection, dict) else None
        if (not isinstance(job, dict) or job.get("job_id") != handoff["job_id"]
                or inspection.get("client_mac") != handoff["client_mac"]
                or job.get("boot_method") != "pxe"
                or job.get("admission_mode") != "interactive"
                or job.get("operation") != "restore"
                or job.get("target_type") not in {"disk", "partition"}):
            self._show_error(RuntimeError(self.tr("pxe_inspection_invalid")))
            return
        collected: dict[str, Any] = {}
        def accept_inventory(value: Any) -> None:
            collected["inventory"] = value
            finish()
        def accept_interfaces(value: Any) -> None:
            collected["interfaces"] = value
            finish()
        def finish() -> None:
            if "inventory" not in collected or "interfaces" not in collected:
                return
            devices = self._interactive_pxe_targets(collected["inventory"], job["target_type"])
            interfaces = collected["interfaces"]
            interfaces = interfaces.get("interfaces", []) if isinstance(interfaces, dict) else []
            interfaces = [
                item for item in interfaces
                if isinstance(item, dict) and isinstance(item.get("interface"), str)
                and isinstance(item.get("address"), str)
            ]
            if not devices:
                self._show_error(RuntimeError(
                    self.tr("pxe_no_local_target_prefix").format(target_type=job["target_type"])
                ))
                return
            if not interfaces:
                self._show_error(RuntimeError(self.tr("pxe_no_control_interface")))
                return
            self._show_interactive_pxe_enrollment_dialog(handoff, job, devices, interfaces)
        self.api.submit("inventory", on_success=accept_inventory, on_error=self._show_error)
        self.api.submit("network_interfaces", on_success=accept_interfaces, on_error=self._show_error)

    @staticmethod
    def _interactive_pxe_targets(inventory: Any, target_type: str) -> list[dict[str, Any]]:
        if not isinstance(inventory, dict) or target_type not in {"disk", "partition"}:
            return []
        expected = "disk" if target_type == "disk" else "part"
        return [
            item for item in FecloraGTK._flatten_devices(inventory.get("devices"))
            if item.get("type") == expected and isinstance(item.get("path"), str)
            and item["path"].startswith("/dev/")
        ]

    def _show_interactive_pxe_enrollment_dialog(
        self, handoff: dict[str, Any], job: dict[str, Any],
        devices: list[dict[str, Any]], interfaces: list[dict[str, Any]],
    ) -> None:
        operation = job["operation"]
        verb = "ERASE"
        device_labels = [
            " · ".join(str(value) for value in (
                item.get("path"), item.get("model"), item.get("size_bytes"),
                item.get("serial") or item.get("wwn"),
            ) if value)
            for item in devices
        ]
        interface_labels = [
            f"{item['interface']} · {item['address']}/{item.get('prefix_length', '')}"
            for item in interfaces
        ]
        device_picker = Gtk.DropDown.new_from_strings(device_labels)
        interface_picker = Gtk.DropDown.new_from_strings(interface_labels)
        confirmation = Gtk.Entry()
        confirmation.set_placeholder_text(self.tr("pxe_target_approval_placeholder").format(verb=verb))
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.attach(Gtk.Label(label=self.tr("pxe_local_target"), xalign=0), 0, 0, 1, 1)
        grid.attach(device_picker, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label=self.tr("pxe_control_network"), xalign=0), 0, 1, 1, 1)
        grid.attach(interface_picker, 1, 1, 1, 1)
        grid.attach(Gtk.Label(label=self.tr("pxe_typed_approval"), xalign=0), 0, 2, 1, 1)
        grid.attach(confirmation, 1, 2, 1, 1)
        warning = Gtk.Label(
            label=self.tr("pxe_ready_warning"),
            xalign=0, wrap=True,
        )
        warning.add_css_class("dim-label")
        grid.attach(warning, 0, 3, 2, 1)
        dialog = Adw.MessageDialog.new(
            self.window, self.tr("pxe_enrollment_heading"),
            self.tr("pxe_enrollment_description").format(
                job_id=handoff["job_id"], operation=operation, target_type=job["target_type"],
            ),
        )
        dialog.set_extra_child(grid)
        dialog.add_response("cancel", self.tr("pxe_not_now"))
        dialog.add_response("join", self.tr("pxe_join_deployment"))
        dialog.set_response_appearance("join", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_response_enabled("join", False)
        def update_approval(*_args: Any) -> None:
            index = device_picker.get_selected()
            expected = f"{verb} {devices[index]['path']}" if index < len(devices) else ""
            dialog.set_response_enabled("join", bool(expected) and confirmation.get_text() == expected)
        confirmation.connect("changed", update_approval)
        device_picker.connect("notify::selected", update_approval)
        def respond(_dialog: Adw.MessageDialog, response: str) -> None:
            if response != "join":
                return
            device_index = device_picker.get_selected()
            interface_index = interface_picker.get_selected()
            if device_index >= len(devices) or interface_index >= len(interfaces):
                self._show_error(RuntimeError(self.tr("pxe_target_selection_invalid")))
                return
            device = devices[device_index]
            interface = interfaces[interface_index]
            self.api.submit(
                "start_client_job",
                {
                    "host": handoff["host"], "port": handoff["port"],
                    "job_id": handoff["job_id"], "device_path": device["path"],
                    "confirmation": confirmation.get_text(), "compression": "none",
                    "network_interface": interface["interface"],
                    "source_address": interface["address"],
                },
                on_success=lambda status: self.toast_overlay.add_toast(Adw.Toast.new(
                    self.tr("pxe_client_session_phase").format(phase=status.get("phase", "connecting"))
                )),
                on_error=self._show_error,
            )
        dialog.connect("response", respond)
        dialog.present()

    def _open_operation_workflow(self, _button: Gtk.Button, operation_id: str) -> None:
        """Open the existing operation form with a semantic operation preselected."""
        self._select_page(None, "operations")
        try:
            self._set_capture_operation(operation_id)
        except (KeyError, AttributeError):
            self.toast_overlay.add_toast(Adw.Toast.new(self.tr("workflow_unavailable")))

    def _open_remote_clone_workflow(self, _button: Gtk.Button) -> None:
        """Open the shared remote-node wizard for the selected clone/restore family."""
        family_index = getattr(self, "capture_family", None)
        family = (
            OPERATION_FAMILIES[family_index.get_selected()].family_id
            if family_index is not None and family_index.get_selected() < len(OPERATION_FAMILIES)
            else "clone"
        )
        self._select_page(None, "remote-jobs")
        operation = getattr(self, "remote_job_form", {}).get("operation")
        if isinstance(operation, Gtk.DropDown):
            operation.set_selected(0 if family == "restore" else 2)
            self._remote_job_form_changed()

    def _clear_page(self) -> None:
        child = self.page_body.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            self.page_body.remove(child)
            child = following

    def _select_page(self, _row: Gtk.Widget | None, page_id: str) -> None:
        # Only the four operator workflows are routable in the disposable Live UI.
        # Keep legacy/admin implementations unreachable even if a stale callback
        # or internal caller still supplies an old page identifier.
        if page_id not in self.navigation_page_ids and not (
            page_id == "server" and getattr(self, "_active_page", None) == "remote-jobs"
        ):
            return
        self._active_page = page_id
        self._page_generation = getattr(self, "_page_generation", 0) + 1
        if hasattr(self, "home_button"):
            self.home_button.set_visible(page_id != "overview")
        self._clear_page()
        page_title = self.tr(PAGE_MESSAGE_KEYS[page_id])
        self.page_title.set_text(page_title)
        if hasattr(self, "window_title"):
            self.window_title.set_title(page_title)
        if page_id == "overview":
            self.page_description.set_text(self.tr("overview_description"))
            cards = Gtk.Grid()
            cards.set_column_spacing(16)
            cards.set_row_spacing(16)
            cards.set_column_homogeneous(True)
            cards.set_row_homogeneous(True)
            self.page_body.append(cards)

            workflows = (
                ("quick_clone", "clone_disk", "drive-harddisk"),
                ("quick_create_image", "capture_disk", "drive-removable-media"),
                ("quick_restore", "restore_disk", "document-revert"),
                ("quick_recover_files", None, "folder-open"),
            )
            for index, (label_key, operation_id, icon_name) in enumerate(workflows):
                card = Gtk.Button()
                card.add_css_class("card")
                card.set_hexpand(True)
                card.set_vexpand(True)
                card_content = self._box(Gtk.Orientation.VERTICAL, 8)
                card_content.set_margin_top(22)
                card_content.set_margin_bottom(22)
                card_content.set_margin_start(18)
                card_content.set_margin_end(18)
                icon = Gtk.Image.new_from_icon_name(icon_name)
                icon.set_pixel_size(40)
                label = Gtk.Label(label=self.tr(label_key))
                label.add_css_class("title-3")
                card_content.append(icon)
                card_content.append(label)
                card.set_child(card_content)
                if operation_id is None:
                    card.connect("clicked", lambda _button: self._select_page(None, "images"))
                else:
                    card.connect("clicked", self._open_operation_workflow, operation_id)
                cards.attach(card, index % 2, index // 2, 1, 1)


        elif page_id == "images":
            self._show_images_page()
        elif page_id == "remote-jobs":
            self._show_remote_jobs_page()
        elif page_id == "server":
            self._show_server_status_page()
        elif page_id == "operations":
            operations_page_generation = self._page_generation
            self._capture_page_generation = operations_page_generation
            self._capture_catalog_generation = getattr(self, "_capture_catalog_generation", 0) + 1
            self.page_description.set_text(self.tr("cap_description"))
            self._append_local_network_setup(visible=False)

            def capture_group(title: str, description: str = "") -> Adw.PreferencesGroup:
                group = Adw.PreferencesGroup(title=title, description=description)
                self.page_body.append(group)
                return group

            def capture_row(group: Adw.PreferencesGroup, title: str, widget: Gtk.Widget) -> Adw.ActionRow:
                row = Adw.ActionRow(title=title)
                row.add_suffix(widget)
                row.set_activatable_widget(widget)
                group.add(row)
                return row

            def capture_action(group: Adw.PreferencesGroup, title: str, button: Gtk.Button) -> None:
                capture_row(group, title, button)

            self.capture_summary = Gtk.Label(label=self.tr("cap_query_inventory"), xalign=0)
            self.capture_summary.set_wrap(True)
            self.capture_summary.set_selectable(True)
            summary_group = capture_group(self.tr("cap_summary_group"))
            capture_row(summary_group, self.tr("cap_devices"), self.capture_summary)
            self.capture_family = Gtk.DropDown.new_from_strings([
                self.tr(family.label_key) for family in OPERATION_FAMILIES
            ])
            self.capture_family.connect("notify::selected", self._capture_family_changed)
            capture_row(summary_group, self.tr("workflow_family"), self.capture_family)
            self.remote_clone_button = Gtk.Button(label=self.tr("remote_job_form_clone") + " · Live a Live")
            self.remote_clone_button.connect("clicked", self._open_remote_clone_workflow)
            self.remote_clone_action = capture_row(
                summary_group, self.tr("remote_job_form_clone") + " · Live a Live",
                self.remote_clone_button,
            )
            self.remote_clone_action.set_visible(False)
            self.capture_operation_ids = []
            self.capture_kind = Gtk.DropDown.new_from_strings([self.tr(operation.label_key) for operation in CAPTURE_OPERATIONS])
            self.capture_kind.connect("notify::selected", self._capture_mode_changed)
            capture_row(summary_group, self.tr("cap_operation"), self.capture_kind)
            self.capture_family.set_selected(0)
            self.capture_workflow_hint = Gtk.Label(label="", xalign=0)
            self.capture_workflow_hint.set_wrap(True)
            self.capture_workflow_hint.set_selectable(True)
            capture_row(summary_group, self.tr("cap_workflow_guidance"), self.capture_workflow_hint)

            source_group = capture_group(self.tr("cap_source_target_image"))
            self.capture_answer_group = capture_group(
                self.tr("local_answer_source"),
                self.tr("local_answer_source_description"),
            )
            self.capture_answer_partitions = []
            self.capture_answer_partition = Gtk.DropDown.new_from_strings([
                self.tr("local_answer_no_partitions")
            ])
            capture_row(
                self.capture_answer_group, self.tr("local_answer_partition"),
                self.capture_answer_partition,
            )
            self.capture_answer_status = Gtk.Label(
                label=self.tr("local_answer_select_partition"), xalign=0
            )
            self.capture_answer_status.set_wrap(True)
            capture_row(
                self.capture_answer_group, self.tr("local_answer_status"),
                self.capture_answer_status,
            )
            self.capture_answer_button = Gtk.Button(
                label=self.tr("local_answer_choose_file")
            )
            self.capture_answer_button.set_sensitive(False)
            self.capture_answer_button.connect("clicked", self._choose_local_answer_file)
            capture_action(
                self.capture_answer_group, self.tr("local_answer_action"),
                self.capture_answer_button,
            )
            self.capture_answer_group.set_visible(False)

            self.capture_source = Gtk.DropDown.new_from_strings([self.tr("cap_loading_devices")])
            self.capture_source_label = capture_row(source_group, self.tr("cap_source"), self.capture_source)
            self.capture_target = Gtk.DropDown.new_from_strings([self.tr("cap_loading_devices")])
            self.capture_target_label = capture_row(source_group, self.tr("cap_target"), self.capture_target)
            self.capture_batch_targets = Gtk.Entry()
            self.capture_batch_targets.set_placeholder_text(self.tr("cap_batch_targets_hint"))
            self.capture_batch_targets_row = capture_row(source_group, self.tr("cap_batch_targets"), self.capture_batch_targets)
            self.capture_batch_targets_row.set_visible(False)
            self.capture_batch_targets.connect("changed", self._update_capture_confirmation_hint)
            self.capture_image_select = Gtk.DropDown.new_from_strings([self.tr("cap_loading_images")])
            self.capture_image_select_label = capture_row(source_group, self.tr("cap_existing_image"), self.capture_image_select)
            self.capture_image_url = Gtk.Entry()
            self.capture_image_url.set_placeholder_text(self.tr("http_https_url"))
            self.capture_image_url_row = capture_row(source_group, self.tr("http_https_url"), self.capture_image_url)
            self.capture_image_url_row.set_visible(False)
            self.capture_image_url.connect("changed", self._capture_image_url_changed)
            self.capture_source.connect("notify::selected", self._update_capture_confirmation_hint)
            self.capture_target.connect("notify::selected", self._update_capture_confirmation_hint)
            self.capture_image_select.connect("notify::selected", self._update_capture_confirmation_hint)
            self.capture_repository = Gtk.DropDown.new_from_strings([self.tr("cap_loading_repositories")])
            self.capture_repository.connect("notify::selected", self._capture_repository_changed)
            self.capture_repository_label = capture_row(source_group, self.tr("cap_image_repository"), self.capture_repository)
            self.capture_local_device = Gtk.DropDown.new_from_strings([self.tr("local_repo_no_devices")])
            capture_row(source_group, self.tr("local_repo_mount_device"), self.capture_local_device)
            capture_local_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.capture_mount_local = Gtk.Button(label=self.tr("local_repo_mount"))
            self.capture_unmount_local = Gtk.Button(label=self.tr("local_repo_unmount"))
            capture_local_actions.append(self.capture_mount_local)
            capture_local_actions.append(self.capture_unmount_local)
            source_group.add(capture_local_actions)
            self.capture_mount_local.connect("clicked", self._mount_selected_capture_repository)
            self.capture_unmount_local.connect("clicked", self._unmount_selected_capture_repository)
            self.api.submit(
                "inventory", on_success=self._populate_capture_mountable_devices,
                on_error=lambda error: self.capture_status.set_text(self.tr("image_operation_failed_prefix") + str(error))
                if hasattr(self, "capture_status") else None,
            )

            confirmation_group = capture_group(self.tr("cap_confirmation_generation"), self.tr("cap_confirmation_hint"))
            self.capture_review_summary = Gtk.Label(label="", xalign=0)
            self.capture_review_summary.set_wrap(True)
            self.capture_review_summary.set_selectable(True)
            capture_row(confirmation_group, self.tr("cap_review_operation"), self.capture_review_summary)
            self.capture_confirmation = Gtk.Entry()
            self.capture_confirmation_label = capture_row(confirmation_group, self.tr("cap_destructive_confirmation"), self.capture_confirmation)
            self.capture_confirmation.set_placeholder_text(self.tr("cap_erase_build_hint"))
            self.capture_base_iso = Gtk.Entry()
            self.capture_base_iso_label = capture_row(confirmation_group, self.tr("cap_base_iso"), self.capture_base_iso)
            self.capture_base_iso.set_placeholder_text(self.tr("cap_base_iso_hint"))
            self.capture_target_wwn = Gtk.Entry()
            self.capture_target_wwn_row = capture_row(confirmation_group, self.tr("cap_target_wwn"), self.capture_target_wwn)
            self.capture_target_wwn.set_placeholder_text(self.tr("cap_target_wwn"))
            self.capture_target_serial = Gtk.Entry()
            self.capture_target_serial_row = capture_row(confirmation_group, self.tr("cap_target_serial"), self.capture_target_serial)
            self.capture_target_serial.set_placeholder_text(self.tr("cap_target_serial"))
            self.capture_bundle_name = Gtk.Entry()
            self.capture_bundle_name_label = capture_row(confirmation_group, self.tr("cap_bundle_name"), self.capture_bundle_name)
            self.capture_bundle_name.set_text("fleet-deployment-bundle")
            self.capture_deployment_job_scroller = Gtk.ScrolledWindow()
            self.capture_deployment_job_label = capture_row(confirmation_group, self.tr("cap_deployment_job_json"), self.capture_deployment_job_scroller)
            self.capture_deployment_job = Gtk.TextView()
            self.capture_deployment_job.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.capture_deployment_job.set_size_request(-1, 140)
            self.capture_deployment_job_scroller.set_child(self.capture_deployment_job)

            btrfs_group = capture_group(self.tr("cap_btrfs"), self.tr("cap_btrfs_desc"))
            self.capture_btrfs_source = Gtk.Entry()
            self.capture_btrfs_source_row = capture_row(btrfs_group, self.tr("cap_btrfs_source"), self.capture_btrfs_source)
            self.capture_btrfs_source.set_placeholder_text(self.tr("cap_subvolume_path"))
            self.capture_btrfs_parent = Gtk.Entry()
            self.capture_btrfs_parent_row = capture_row(btrfs_group, self.tr("cap_incremental_parent"), self.capture_btrfs_parent)
            self.capture_btrfs_parent.set_placeholder_text(self.tr("cap_parent_path"))
            self.capture_btrfs_target = Gtk.Entry()
            self.capture_btrfs_target_row = capture_row(btrfs_group, self.tr("cap_btrfs_target"), self.capture_btrfs_target)
            self.capture_btrfs_target.set_placeholder_text(self.tr("cap_mounted_path"))
            self.capture_btrfs_receive_parent = Gtk.Entry()
            self.capture_btrfs_receive_parent_row = capture_row(btrfs_group, self.tr("cap_received_parent"), self.capture_btrfs_receive_parent)
            self.capture_btrfs_receive_parent.set_placeholder_text(self.tr("cap_received_parent_path"))

            format_group = capture_group(self.tr("cap_format_protection"))
            self.capture_image_id = Gtk.Entry()
            self.capture_image_id_label = capture_row(format_group, self.tr("cap_image_id"), self.capture_image_id)
            self.capture_image_id.set_placeholder_text(self.tr("cap_image_id"))
            self.capture_format = Gtk.DropDown.new_from_strings(["QCOW2", self.tr("cap_format_bundle")])
            self.capture_format.set_selected(1)
            self.capture_format_label = capture_row(format_group, self.tr("cap_image_format"), self.capture_format)
            self.capture_compression = Gtk.DropDown.new_from_strings(["Zstandard", "LZ4", "Gzip", "XZ", self.tr("cap_no_compression")])
            self.capture_compression_row = capture_row(format_group, self.tr("cap_compression"), self.capture_compression)
            self.capture_passphrase_toggle = Gtk.CheckButton(label=self.tr("cap_passphrase_encrypt"))
            self.capture_passphrase_toggle_row = capture_row(format_group, self.tr("cap_passphrase_encryption"), self.capture_passphrase_toggle)
            self.capture_passphrase = Gtk.PasswordEntry()
            self.capture_passphrase_row = capture_row(format_group, self.tr("cap_passphrase"), self.capture_passphrase)
            self.capture_passphrase.set_show_peek_icon(True)
            self.capture_passphrase.set_placeholder_text(self.tr("one_time_age_passphrase"))
            self.capture_passphrase_toggle.connect("toggled", self._capture_encryption_changed)
            self.capture_format.connect("notify::selected", self._capture_mode_changed)
            self.capture_passphrase_row.set_visible(False)
            self.capture_passphrase_toggle_row.set_visible(False)

            recovery_group = capture_group(self.tr("cap_ddrescue"))
            self.capture_retry = Gtk.DropDown.new_from_strings(["3"])
            self.capture_retry_row = capture_row(recovery_group, self.tr("cap_retry_passes"), self.capture_retry)
            self.capture_retry.set_selected(0)
            self.capture_retry_row.set_visible(False)
            self.capture_resume = Gtk.CheckButton(label=self.tr("cap_resume_existing"))
            self.capture_resume_row = capture_row(recovery_group, self.tr("cap_resume_recovery"), self.capture_resume)

            execution_group = capture_group(self.tr("cap_execution_tracking"))
            self.capture_start = Gtk.Button(label=self.tr("cap_start_capture"))
            self.capture_start.connect("clicked", self._start_disk_capture)
            capture_action(execution_group, self.tr("cap_start_operation"), self.capture_start)
            self.capture_cancel = Gtk.Button(label=self.tr("cap_request_cancel"))
            self.capture_cancel.set_sensitive(False)
            self.capture_cancel.connect("clicked", self._cancel_disk_capture)
            capture_action(execution_group, self.tr("cap_cancel_active"), self.capture_cancel)
            self.capture_progress = Gtk.ProgressBar()
            self.capture_progress.set_show_text(True)
            capture_row(execution_group, self.tr("cap_progress"), self.capture_progress)
            self.capture_result = Gtk.Label(label="", xalign=0)
            self.capture_result.set_wrap(True)
            self.capture_result.set_selectable(True)
            capture_row(execution_group, self.tr("cap_result"), self.capture_result)

            # Progressive operation flow: select the task, choose devices and
            # repositories, configure image options when relevant, then review.
            self.capture_wizard_groups = {
                "selection": summary_group,
                "devices": source_group,
                "format": format_group,
                "btrfs": btrfs_group,
                "recovery": recovery_group,
                "review": confirmation_group,
                "execution": execution_group,
            }
            self.capture_wizard_step = 0
            self.capture_wizard_status = Gtk.Label(label="", xalign=0)
            self.capture_wizard_status.set_wrap(True)
            self.page_body.append(self.capture_wizard_status)
            wizard_navigation = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.page_body.append(wizard_navigation)
            self.capture_wizard_back = Gtk.Button(label=self.tr("remote_job_wizard_back"))
            self.capture_wizard_back.connect(
                "clicked", lambda _button: self._set_capture_wizard_step(self.capture_wizard_step - 1)
            )
            wizard_navigation.append(self.capture_wizard_back)
            self.capture_wizard_next = Gtk.Button(label=self.tr("remote_job_wizard_next"))
            self.capture_wizard_next.add_css_class("suggested-action")
            self.capture_wizard_next.connect("clicked", self._advance_capture_wizard)
            wizard_navigation.append(self.capture_wizard_next)
            self.capture_wizard = ProgressiveWizard(
                self.capture_wizard_groups, self.capture_wizard_status,
                self.capture_wizard_back, self.capture_wizard_next, self.tr,
            )

            self.capture_inventory_devices = []
            self.capture_inventory = {}
            self._capture_family_changed(self.capture_family, None)
            self._set_capture_wizard_step(0)

            self.api.submit(
                "inventory",
                on_success=lambda response: self._populate_capture_devices(response)
                if operations_page_generation == self._page_generation else None,
                on_error=lambda error: self._capture_failed(error)
                if operations_page_generation == self._page_generation else None,
            )
            self._capture_local_repositories = None
            self._capture_remote_repositories = None
            self._capture_s3_repositories = None
            self.api.submit(
                "local_repositories",
                on_success=lambda response: self._populate_capture_local_repositories(response)
                if operations_page_generation == self._page_generation else None,
                on_error=lambda error: self._capture_failed(error)
                if operations_page_generation == self._page_generation else None,
            )
            self.api.submit(
                "remote_repositories",
                on_success=lambda response: self._populate_capture_repositories(response)
                if operations_page_generation == self._page_generation else None,
                on_error=lambda error: self._capture_failed(error)
                if operations_page_generation == self._page_generation else None,
            )
            self.api.submit(
                "s3_repositories",
                on_success=lambda response: self._populate_capture_s3_repositories(response)
                if operations_page_generation == self._page_generation else None,
                on_error=lambda error: self._capture_failed(error)
                if operations_page_generation == self._page_generation else None,
            )

            active_operation_id = getattr(self, "active_capture_id", None)
            if active_operation_id:
                self.capture_start.set_sensitive(False)
                self.capture_cancel.set_sensitive(True)
                self.capture_result.set_text(self.tr("cap_resume_tracking") + active_operation_id + "…")
                self._set_capture_wizard_step(3 if self._capture_wizard_has_options() else 2)
                self._poll_capture_status(active_operation_id, operations_page_generation)

        else:
            self.page_description.set_text(self.tr("screen_not_migrated"))

    def _choose_local_answer_file(self, _button: Gtk.Button) -> None:
        if not self.capture_answer_partitions:
            self.capture_answer_status.set_text(self.tr("local_answer_no_partitions"))
            return
        selected = self.capture_answer_partition.get_selected()
        if selected >= len(self.capture_answer_partitions):
            return
        device_path = self.capture_answer_partitions[selected].get("path")
        generation = self._page_generation
        self.capture_answer_button.set_sensitive(False)
        self.capture_answer_status.set_text(self.tr("local_answer_mounting"))
        self.api.submit(
            "mount_answer_partition", {"device_path": device_path},
            on_success=lambda result: self._local_answer_partition_mounted(result, generation)
            if generation == self._page_generation else self.api.submit(
                "unmount_answer_partition", {"mount_token": result.get("mount_token")}
            ),
            on_error=lambda error: self._local_answer_failed(error)
            if generation == self._page_generation else None,
        )

    def _local_answer_partition_mounted(self, result: dict[str, Any], generation: int) -> None:
        token = result.get("mount_token")
        mountpoint = result.get("mountpoint")
        if not isinstance(token, str) or not isinstance(mountpoint, str):
            self._local_answer_failed(RuntimeError(self.tr("local_answer_mount_invalid")))
            return
        self._show_local_answer_chooser(mountpoint, token, generation)

    def _show_local_answer_chooser(self, mountpoint: str, token: str, generation: int) -> None:
        if generation != self._page_generation:
            self.api.submit("unmount_answer_partition", {"mount_token": token})
            return
        dialog = Gtk.FileChooserNative.new(
            self.tr("local_answer_choose_title"), self.window,
            Gtk.FileChooserAction.OPEN, self.tr("open"), self.tr("cancel"),
        )
        dialog.set_current_folder(Gio.File.new_for_path(mountpoint))
        file_filter = Gtk.FileFilter()
        file_filter.set_name(self.tr("local_answer_json_files"))
        file_filter.add_pattern("*.json")
        dialog.add_filter(file_filter)

        def response(chooser: Gtk.NativeDialog, response_id: int) -> None:
            selected_file = chooser.get_file() if response_id == Gtk.ResponseType.ACCEPT else None
            chooser.destroy()
            if selected_file is None:
                self.api.submit(
                    "unmount_answer_partition", {"mount_token": token},
                    on_success=lambda _result: self._local_answer_selection_cancelled()
                    if generation == self._page_generation else None,
                    on_error=lambda error: self._local_answer_failed(error)
                    if generation == self._page_generation else None,
                )
                return
            selected_path = selected_file.get_path()
            if not selected_path:
                self._local_answer_failed(RuntimeError(self.tr("local_answer_file_path_invalid")), reenable=False)
                self._show_local_answer_chooser(mountpoint, token, generation)
                return
            self.capture_answer_status.set_text(self.tr("local_answer_validating"))
            self.api.submit(
                "join_local_answer",
                {"source_path": selected_path, "mount_token": token},
                on_success=lambda joined: self._local_answer_joined(joined, token, generation)
                if generation == self._page_generation else self.api.submit(
                    "unmount_answer_partition", {"mount_token": token}
                ),
                on_error=lambda error: self._local_answer_retry(error, mountpoint, token, generation)
                if generation == self._page_generation else self.api.submit(
                    "unmount_answer_partition", {"mount_token": token}
                ),
            )

        dialog.connect("response", response)
        dialog.show()

    def _local_answer_retry(
        self, error: Exception, mountpoint: str, token: str, generation: int,
    ) -> None:
        self._local_answer_failed(error, reenable=False)
        self._show_local_answer_chooser(mountpoint, token, generation)

    def _local_answer_joined(
        self, result: dict[str, Any], token: str, generation: int,
    ) -> None:
        self.capture_answer_status.set_text(
            self.tr("local_answer_joined").format(job_id=result.get("job_id", ""))
        )
        self.capture_answer_button.set_sensitive(False)
        self.capture_start.set_sensitive(False)
        self.api.submit(
            "unmount_answer_partition", {"mount_token": token},
            on_error=lambda error: self._local_answer_failed(error, reenable=False)
            if generation == self._page_generation else None,
        )

    def _local_answer_selection_cancelled(self) -> None:
        self.capture_answer_status.set_text(self.tr("local_answer_cancelled"))
        self.capture_answer_button.set_sensitive(bool(self.capture_answer_partitions))

    def _local_answer_failed(self, error: Exception, *, reenable: bool = True) -> None:
        self.capture_answer_status.set_text(
            self.tr("local_answer_error") + " " + str(error)
        )
        if reenable:
            self.capture_answer_button.set_sensitive(bool(self.capture_answer_partitions))
        self.toast_overlay.add_toast(Adw.Toast.new(self.tr("local_answer_error")))

    def _inspection_error_identifiers(self, response: dict[str, Any]) -> list[str]:
        errors = response.get("inspection_errors") or []
        if not isinstance(errors, list):
            return []
        identifiers = []
        for item in errors:
            if isinstance(item, dict):
                identifier = item.get("operation_id") or item.get("job_id") or item.get("path")
                identifiers.append(str(identifier or self.tr("history_unknown_record")))
            else:
                identifiers.append(self.tr("history_unknown_record"))
        return identifiers

    def _set_inspection_warning(self, label: Gtk.Label, identifiers: list[str]) -> None:
        if identifiers:
            label.set_text(
                self.tr("history_inspection_warning").format(
                    count=len(identifiers),
                    identifiers=", ".join(identifiers[:10]),
                    remainder=(f" {self.tr('history_inspection_remainder').format(count=len(identifiers) - 10)}" if len(identifiers) > 10 else ""),
                )
            )
        else:
            label.set_text("")

    def _history_page(self, title: str, columns: tuple[str, ...], action: str, key: str, renderer: Any) -> None:
        self._history_page_generation = self._page_generation
        self.page_description.set_text(title)
        history_group = Adw.PreferencesGroup(title=self.tr("history_query"))
        self.page_body.append(history_group)
        self.history_summary = Gtk.Label(label=self.tr("querying_records"), xalign=0)
        summary_row = Adw.ActionRow(title=self.tr("status"), subtitle=title)
        summary_row.add_suffix(self.history_summary)
        history_group.add(summary_row)
        refresh = Gtk.Button(label=self.tr("refresh"))
        refresh.connect("clicked", lambda _button: self._refresh_history(action, key, renderer))
        refresh_row = Adw.ActionRow(title=self.tr("refresh_history"))
        refresh_row.add_suffix(refresh)
        refresh_row.set_activatable_widget(refresh)
        history_group.add(refresh_row)
        self.history_inspection_group = Adw.PreferencesGroup(
            title=self.tr("inspection_errors"),
            description=self.tr("inspection_hold"),
        )
        self.history_inspection_summary = Gtk.Label(label="", xalign=0)
        self.history_inspection_summary.set_wrap(True)
        self.history_inspection_summary.set_selectable(True)
        inspection_row = Adw.ActionRow(title=self.tr("affected_records"))
        inspection_row.add_suffix(self.history_inspection_summary)
        self.history_inspection_group.add(inspection_row)
        self.history_inspection_group.set_visible(False)
        self.page_body.append(self.history_inspection_group)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        self.history_grid = Gtk.Grid(column_spacing=14, row_spacing=8)
        scroller.set_child(self.history_grid)
        self.page_body.append(scroller)
        self.history_columns = columns
        self._refresh_history(action, key, renderer)

    def _refresh_history(self, action: str, key: str, renderer: Any) -> None:
        self._history_refresh_generation = getattr(self, "_history_refresh_generation", 0) + 1
        generation = self._history_refresh_generation
        page_generation = self._history_page_generation
        self.history_summary.set_text(self.tr("querying") + " " + action + "…")
        self.api.submit(
            action,
            on_success=lambda response: self._show_history_rows(response, key, renderer)
            if page_generation == self._page_generation and generation == self._history_refresh_generation else None,
            on_error=lambda error: self._history_failed(error)
            if page_generation == self._page_generation and generation == self._history_refresh_generation else None,
        )

    def _show_history_rows(self, response: dict[str, Any], key: str, renderer: Any) -> None:
        grid = self.history_grid
        while child := grid.get_first_child():
            grid.remove(child)
        for column, heading in enumerate(self.history_columns):
            label = Gtk.Label(label=heading, xalign=0)
            label.add_css_class("heading")
            grid.attach(label, column, 0, 1, 1)
        rows = response.get(key) or []
        for row, item in enumerate(rows, start=1):
            for column, value in enumerate(renderer(item)):
                label = Gtk.Label(label=str(value), xalign=0)
                label.set_selectable(True)
                label.set_wrap(True)
                grid.attach(label, column, row, 1, 1)
        inspection_errors = self._inspection_error_identifiers(response)
        self._set_inspection_warning(self.history_inspection_summary, inspection_errors)
        self.history_inspection_group.set_visible(bool(inspection_errors))
        self.history_summary.set_text(
            f"{self.tr('readable_records')}: {len(rows)} · {self.tr('inspection_errors_count')}: {len(inspection_errors)}"
            if inspection_errors else f"{self.tr('records')}: {len(rows)}"
        )

    def _history_failed(self, error: Exception) -> None:
        self.history_summary.set_text(self.tr("history_query_failed") + " " + str(error))

    def _show_server_status_page(self) -> None:
        self._server_status_page_generation = getattr(self, "_server_status_page_generation", 0) + 1
        self._server_window_page_generation = self._page_generation
        self.page_description.set_text(self.tr("server_admin_description"))

        def add_row(group: Adw.PreferencesGroup, title: str, widget: Gtk.Widget) -> Adw.ActionRow:
            row = Adw.ActionRow(title=title)
            row.add_suffix(widget)
            row.set_activatable_widget(widget)
            group.add(row)
            if isinstance(widget, Gtk.Entry):
                widget.set_hexpand(True)
                widget.set_width_chars(24)
            return row

        status_group = Adw.PreferencesGroup(
            title=self.tr("server_status"),
            description=self.tr("server_health"),
        )
        self.page_body.append(status_group)
        self.server_status = Gtk.Label(label=self.tr("querying_server"), xalign=0)
        self.server_status.set_wrap(True)
        self.server_status.set_selectable(True)
        status_row = Adw.ActionRow(title=self.tr("summary"))
        status_row.set_subtitle(self.tr("privileged_api_status"))
        status_row.add_suffix(self.server_status)
        status_group.add(status_row)
        refresh = Gtk.Button(label=self.tr("refresh"))
        refresh.connect("clicked", self._refresh_server_status)
        add_row(status_group, self.tr("refresh_status"), refresh)

        server_group = Adw.PreferencesGroup(
            title=self.tr("server"),
            description=self.tr("server_admin_description"),
        )
        self.page_body.append(server_group)
        self.server_interface = Gtk.DropDown.new_from_strings([self.tr("server_interfaces_loading")])
        add_row(server_group, self.tr("server_interface"), self.server_interface)
        bootstrap = Gtk.Button(label=self.tr("initial_setup"))
        bootstrap.connect("clicked", self._bootstrap_server)
        add_row(server_group, self.tr("initial_setup"), bootstrap)

        pxe_group = Adw.PreferencesGroup(
            title=self.tr("pxe_services"),
            description=self.tr("pxe_description"),
        )
        self.page_body.append(pxe_group)
        self.pxe_mode = Gtk.DropDown.new_from_strings([self.tr("proxy_dhcp"), self.tr("isolated_network")])
        add_row(pxe_group, self.tr("network_mode"), self.pxe_mode)
        self.pxe_pool_start = Gtk.Entry()
        self.pxe_pool_start.set_text("192.168.50.100")
        self.pxe_pool_start_row = add_row(pxe_group, self.tr("dhcp_range_start"), self.pxe_pool_start)
        self.pxe_pool_end = Gtk.Entry()
        self.pxe_pool_end.set_text("192.168.50.200")
        self.pxe_pool_end_row = add_row(pxe_group, self.tr("dhcp_range_end"), self.pxe_pool_end)
        self.pxe_lease = Gtk.Entry()
        self.pxe_lease.set_text("1h")
        add_row(pxe_group, self.tr("lease_duration"), self.pxe_lease)
        self.pxe_gateway = Gtk.Entry()
        self.pxe_gateway.set_placeholder_text(self.tr("optional_ipv4_gateway"))
        self.pxe_gateway_row = add_row(pxe_group, self.tr("ipv4_gateway"), self.pxe_gateway)
        self.pxe_dns = Gtk.Entry()
        self.pxe_dns.set_placeholder_text(self.tr("optional_ipv4_dns"))
        self.pxe_dns_row = add_row(pxe_group, self.tr("dns_server"), self.pxe_dns)
        self.pxe_port = Gtk.Entry()
        self.pxe_port.set_text("8080")
        add_row(pxe_group, self.tr("http_port"), self.pxe_port)
        self.pxe_max_clients = Gtk.Entry()
        self.pxe_max_clients.set_placeholder_text(self.tr("optional_max_clients"))
        add_row(pxe_group, self.tr("client_limit"), self.pxe_max_clients)
        self.pxe_max_duration = Gtk.Entry()
        self.pxe_max_duration.set_placeholder_text(self.tr("optional_max_duration"))
        add_row(pxe_group, self.tr("max_duration"), self.pxe_max_duration)
        self.pxe_authoritative = Gtk.CheckButton(label=self.tr("dhcp_authoritative_confirm"))
        self.pxe_authoritative_row = add_row(pxe_group, self.tr("dhcp_authorization"), self.pxe_authoritative)
        self.pxe_manifest_url = Gtk.Entry()
        self.pxe_manifest_url.set_placeholder_text(self.tr("http_https_url"))
        for field in (
            self.pxe_pool_start, self.pxe_pool_end, self.pxe_lease, self.pxe_gateway,
            self.pxe_dns, self.pxe_port, self.pxe_max_clients, self.pxe_max_duration,
            self.pxe_manifest_url,
        ):
            field.connect("changed", self._pxe_inputs_changed)
        self.pxe_authoritative.connect("toggled", self._pxe_inputs_changed)
        self.server_interface.connect("notify::selected", self._pxe_inputs_changed)
        validate = Gtk.Button(label=self.tr("validate_profile"))
        validate.connect("clicked", self._validate_pxe_profile)
        add_row(pxe_group, self.tr("preflight_no_changes"), validate)
        self.pxe_start = Gtk.Button(label=self.tr("start_pxe"))
        self.pxe_start.set_sensitive(False)
        self.pxe_start.connect("clicked", self._start_pxe_services)
        add_row(pxe_group, self.tr("pxe_start"), self.pxe_start)
        stop = Gtk.Button(label=self.tr("stop_pxe"))
        stop.connect("clicked", self._stop_pxe_services)
        add_row(pxe_group, self.tr("pxe_stop"), stop)
        self.pxe_result = Gtk.Label(label=self.tr("pxe_unvalidated"), xalign=0)
        self.pxe_result.set_wrap(True)
        self.pxe_result.set_selectable(True)
        manifest_row = Adw.ActionRow(title=self.tr("http_https_url"))
        manifest_row.add_suffix(self.pxe_manifest_url)
        pxe_group.add(manifest_row)
        result_row = Adw.ActionRow(title=self.tr("validation_result"))
        result_row.add_suffix(self.pxe_result)
        pxe_group.add(result_row)
        self._pxe_profile = None
        self.pxe_mode.connect("notify::selected", self._pxe_mode_changed)
        self._pxe_mode_changed(self.pxe_mode)

        answer_group = Adw.PreferencesGroup(
            title=self.tr("unattended_pxe_answers"),
            description=self.tr("pxe_answers_description"),
        )
        self.page_body.append(answer_group)
        self.pxe_answer_source = Gtk.DropDown.new_from_strings([self.tr("local_file"), self.tr("http_https_url"), self.tr("repository"), self.tr("scp_sshfs"), self.tr("answer_source") + " — " + self.tr("http_https_url"), self.tr("answer_source") + " — " + self.tr("image_repository")])
        add_row(answer_group, self.tr("answer_source"), self.pxe_answer_source)
        self.pxe_answer_job_id = Gtk.Entry()
        self.pxe_answer_job_id.set_placeholder_text(self.tr("deployment_job_optional"))
        add_row(answer_group, self.tr("deployment_job"), self.pxe_answer_job_id)
        self.pxe_answer_path = Gtk.Entry()
        self.pxe_answer_path.set_placeholder_text(self.tr("local_url_repository_path"))
        add_row(answer_group, self.tr("path_or_url"), self.pxe_answer_path)
        self.pxe_answer_repository = Gtk.DropDown.new_from_strings([self.tr("select_repository")])
        add_row(answer_group, self.tr("repository"), self.pxe_answer_repository)
        publish = Gtk.Button(label=self.tr("publish_validate_pxe"))
        publish.connect("clicked", self._publish_pxe_answer)
        add_row(answer_group, self.tr("publication"), publish)
        self.pxe_answer_revoke_id = Gtk.Entry()
        self.pxe_answer_revoke_id.set_placeholder_text(self.tr("published_answer_uuid"))
        add_row(answer_group, self.tr("answer_id"), self.pxe_answer_revoke_id)
        revoke = Gtk.Button(label=self.tr("revoke_pxe_answer"))
        revoke.connect("clicked", self._revoke_pxe_answer)
        add_row(answer_group, self.tr("revocation"), revoke)
        self.pxe_answer_result = Gtk.Label(label=self.tr("no_publication_requested"), xalign=0)
        self.pxe_answer_result.set_wrap(True)
        self.pxe_answer_result.set_selectable(True)
        answer_result_row = Adw.ActionRow(title=self.tr("result"))
        answer_result_row.add_suffix(self.pxe_answer_result)
        answer_group.add(answer_result_row)

        age_group = Adw.PreferencesGroup(
            title=self.tr("age_passphrase_request"),
        )
        self.page_body.append(age_group)
        self.pxe_passphrase_status = Gtk.Label(label=self.tr("querying_age_passphrase"), xalign=0)
        self.pxe_passphrase_status.set_wrap(True)
        passphrase_status_row = Adw.ActionRow(title=self.tr("age_passphrase_request"))
        passphrase_status_row.add_suffix(self.pxe_passphrase_status)
        age_group.add(passphrase_status_row)
        refresh_passphrase = Gtk.Button(label=self.tr("refresh_status"))
        refresh_passphrase.connect("clicked", lambda _button: self._refresh_pxe_passphrase_status())
        add_row(age_group, self.tr("request_status"), refresh_passphrase)
        self.pxe_passphrase = Gtk.Entry()
        self.pxe_passphrase.set_visibility(False)
        self.pxe_passphrase.set_placeholder_text(self.tr("one_time_age_passphrase"))
        add_row(age_group, self.tr("age_passphrase"), self.pxe_passphrase)
        passphrase_button = Gtk.Button(label=self.tr("deliver_passphrase_worker"))
        passphrase_button.connect("clicked", self._submit_pxe_passphrase)
        add_row(age_group, self.tr("secret_delivery"), passphrase_button)

        self._refresh_pxe_answer_repositories()
        self._refresh_pxe_passphrase_status()
        self._refresh_server_status(None)

    def _refresh_server_status(self, _button: Gtk.Button | None) -> None:
        self._server_status_refresh_generation = getattr(self, "_server_status_refresh_generation", 0) + 1
        generation = self._server_status_refresh_generation
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.server_status_parts: dict[str, Any] = {}
        self.server_status.set_text(self.tr("querying_server_pxe_interfaces"))
        for action, key in (("status", "status"), ("pxe_service_status", "pxe"), ("network_interfaces", "interfaces")):
            self.api.submit(
                action,
                on_success=lambda value, part=key: self._server_status_part(part, value, generation)
                if page_generation == self._server_status_page_generation
                and window_generation == self._page_generation
                and generation == self._server_status_refresh_generation else None,
                on_error=lambda error: self._server_status_failed(error, generation)
                if page_generation == self._server_status_page_generation
                and window_generation == self._page_generation
                and generation == self._server_status_refresh_generation else None,
            )

    def _server_action_done(
        self, result: dict[str, Any], page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        self._server_action_result = result
        self._server_action_results = getattr(self, "_server_action_results", [])
        self._server_action_results.append(result)
        if page_generation is not None and (page_generation != self._server_status_page_generation or window_generation != self._page_generation):
            return
        message = result.get("message") or str(result)
        self.server_status.set_text(str(message))
        self._refresh_server_status(None)

    def _server_action_failed(
        self, error: Exception, page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        self._server_action_errors = getattr(self, "_server_action_errors", [])
        self._server_action_errors.append(str(error))
        if page_generation is not None and (page_generation != self._server_status_page_generation or window_generation != self._page_generation):
            return
        self.server_status.set_text(self.tr("server_admin_error") + " " + str(error))

    def _selected_server_interface(self) -> dict[str, Any] | None:
        selected = self.server_interface.get_selected()
        interfaces = getattr(self, "server_interfaces", [])
        if selected == 0 or selected > len(interfaces):
            return None
        return interfaces[selected - 1]

    def _bootstrap_server(self, _button: Gtk.Button) -> None:
        selected = self._selected_server_interface()
        if not selected:
            self.server_status.set_text(self.tr("select_ipv4_interface"))
            return
        params = {
            "interface": selected.get("interface"), "address": selected.get("address"),
            "prefix_length": selected.get("prefix_length"),
        }
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.api.submit("bootstrap_server", params, on_success=lambda result, page=page_generation, window=window_generation: self._server_action_done(result, page, window), on_error=lambda error, page=page_generation, window=window_generation: self._server_action_failed(error, page, window))

    def _invalidate_pxe_validation(self) -> None:
        self._pxe_validation_generation = getattr(self, "_pxe_validation_generation", 0) + 1
        self._pxe_profile = None
        self._pxe_pending_profile = None
        self.pxe_start.set_sensitive(False)
        self.pxe_result.set_text(self.tr("pxe_unvalidated"))

    def _pxe_inputs_changed(self, *_args: Any) -> None:
        self._invalidate_pxe_validation()

    def _pxe_mode_changed(self, _widget: Gtk.DropDown, _pspec: Any = None) -> None:
        isolated = self.pxe_mode.get_selected() == 1
        for row in (
            self.pxe_pool_start_row, self.pxe_pool_end_row,
            self.pxe_gateway_row, self.pxe_dns_row, self.pxe_authoritative_row,
        ):
            row.set_visible(isolated)
        # A profile validated for the previous DHCP mode must never be startable.
        self._invalidate_pxe_validation()

    def _validate_pxe_profile(self, _button: Gtk.Button) -> None:
        selected = self._selected_server_interface()
        if not selected:
            self.pxe_result.set_text(self.tr("select_server_interface_address"))
            return
        try:
            port = int(self.pxe_port.get_text().strip())
            max_clients_text = self.pxe_max_clients.get_text().strip()
            max_duration_text = self.pxe_max_duration.get_text().strip()
            mode = "isolated" if self.pxe_mode.get_selected() == 1 else "proxy"
            profile = {
                "interface": selected["interface"], "address": selected["address"],
                "prefix_length": selected["prefix_length"], "mode": mode,
                "pool_start": self.pxe_pool_start.get_text().strip() or None if mode == "isolated" else None,
                "pool_end": self.pxe_pool_end.get_text().strip() or None if mode == "isolated" else None,
                "lease_time": self.pxe_lease.get_text().strip(),
                "gateway": self.pxe_gateway.get_text().strip() or None if mode == "isolated" else None,
                "dns_server": self.pxe_dns.get_text().strip() or None if mode == "isolated" else None,
                "http_port": port,
                "authoritative_confirmed": self.pxe_authoritative.get_active() if mode == "isolated" else False,
                "max_clients": int(max_clients_text) if max_clients_text else None,
                "max_duration_seconds": int(max_duration_text) if max_duration_text else None,
                "unattended_manifest_url": self.pxe_manifest_url.get_text().strip() or None,
            }
        except ValueError:
            self.pxe_result.set_text(self.tr("pxe_integer_fields_required"))
            self.pxe_start.set_sensitive(False)
            self._pxe_profile = None
            return
        self.pxe_result.set_text(self.tr("pxe_validation_in_progress"))
        self.pxe_start.set_sensitive(False)
        self._pxe_profile = None
        self._pxe_validation_generation = getattr(self, "_pxe_validation_generation", 0) + 1
        generation = self._pxe_validation_generation
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self._pxe_pending_profile = profile
        self.api.submit(
            "validate_pxe_profile", profile,
            on_success=lambda result, token=generation, page=page_generation, window=window_generation, snapshot=dict(profile): self._pxe_profile_validated(result, token, page, window, snapshot),
            on_error=lambda error, token=generation, page=page_generation, window=window_generation: self._pxe_profile_rejected(error, token, page, window),
        )

    def _pxe_profile_validated(self, result: dict[str, Any], generation: int | None = None, page_generation: int | None = None, window_generation: int | None = None, profile: dict[str, Any] | None = None) -> None:
        if generation != self._pxe_validation_generation or page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        self._pxe_profile = profile
        if self._pxe_profile is None:
            self.pxe_result.set_text(self.tr("pxe_validated_profile_lost"))
            return
        self.pxe_start.set_sensitive(True)
        self.pxe_result.set_text(str(result.get("message") or result))

    def _pxe_profile_rejected(self, error: Exception, generation: int | None = None, page_generation: int | None = None, window_generation: int | None = None) -> None:
        if generation != self._pxe_validation_generation or page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        self._pxe_profile = None
        self.pxe_start.set_sensitive(False)
        self.pxe_result.set_text(self.tr("pxe_profile_validation_failed") + str(error))

    def _start_pxe_services(self, _button: Gtk.Button) -> None:
        if self._pxe_profile is None:
            self.pxe_result.set_text(self.tr("pxe_validate_before_start"))
            return
        self.pxe_result.set_text(self.tr("pxe_starting_services"))
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        profile = dict(self._pxe_profile)
        self.api.submit(
            "start_pxe_services", profile,
            on_success=lambda result, page=page_generation, window=window_generation: self._pxe_action_done(result, page, window),
            on_error=lambda error, page=page_generation, window=window_generation: self._pxe_action_failed(error, page, window),
        )

    def _stop_pxe_services(self, _button: Gtk.Button) -> None:
        self.pxe_result.set_text(self.tr("pxe_stopping_services"))
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.api.submit(
            "stop_pxe_services",
            on_success=lambda result, page=page_generation, window=window_generation: self._pxe_action_done(result, page, window),
            on_error=lambda error, page=page_generation, window=window_generation: self._pxe_action_failed(error, page, window),
        )

    def _pxe_action_done(
        self, result: dict[str, Any], page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        self._pxe_action_result = result
        self._pxe_action_results = getattr(self, "_pxe_action_results", [])
        self._pxe_action_results.append(result)
        if page_generation is not None and (page_generation != self._server_status_page_generation or window_generation != self._page_generation):
            return
        self.pxe_result.set_text(str(result.get("message") or result))
        self._refresh_server_status(None)

    def _pxe_action_failed(
        self, error: Exception, page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        self._pxe_action_errors = getattr(self, "_pxe_action_errors", [])
        self._pxe_action_errors.append(str(error))
        if page_generation is not None and (page_generation != self._server_status_page_generation or window_generation != self._page_generation):
            return
        self.pxe_result.set_text(self.tr("pxe_services_error") + str(error))

    def _refresh_pxe_answer_repositories(self) -> None:
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self._pxe_answer_remote_rows = []
        self._pxe_answer_s3_rows = []
        self._pxe_answer_pending_parts = {"remote", "s3"}
        self._pxe_answer_repository_failed = False
        self.api.submit(
            "remote_repositories",
            on_success=lambda response: self._pxe_answer_remote_repositories(response, page_generation, window_generation)
            if page_generation == self._server_status_page_generation and window_generation == self._page_generation else None,
            on_error=lambda error: self._pxe_answer_repository_error(error, page_generation, window_generation)
            if page_generation == self._server_status_page_generation and window_generation == self._page_generation else None,
        )
        self.api.submit(
            "s3_repositories",
            on_success=lambda response: self._pxe_answer_s3_repositories(response, page_generation, window_generation)
            if page_generation == self._server_status_page_generation and window_generation == self._page_generation else None,
            on_error=lambda error: self._pxe_answer_repository_error(error, page_generation, window_generation)
            if page_generation == self._server_status_page_generation and window_generation == self._page_generation else None,
        )

    def _pxe_answer_remote_repositories(
        self, response: dict[str, Any], page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        if page_generation is not None and (
            page_generation != self._server_status_page_generation or window_generation != self._page_generation
        ):
            return
        self._pxe_answer_remote_rows = [
            item for item in response.get("repositories", [])
            if isinstance(item, dict) and item.get("mounted") and item.get("verified")
        ]
        if page_generation is None:
            self._render_pxe_answer_repositories()
        else:
            self._pxe_answer_repository_part_loaded("remote", page_generation, window_generation)

    def _pxe_answer_s3_repositories(
        self, response: dict[str, Any], page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        if page_generation is not None and (
            page_generation != self._server_status_page_generation or window_generation != self._page_generation
        ):
            return
        self._pxe_answer_s3_rows = [
            item for item in response.get("repositories", [])
            if isinstance(item, dict) and item.get("id")
        ]
        if page_generation is None:
            self._render_pxe_answer_repositories()
        else:
            self._pxe_answer_repository_part_loaded("s3", page_generation, window_generation)

    def _pxe_answer_repository_part_loaded(
        self, part: str, page_generation: int, window_generation: int | None = None
    ) -> None:
        if page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        pending = getattr(self, "_pxe_answer_pending_parts", set())
        pending.discard(part)
        if not pending and not getattr(self, "_pxe_answer_repository_failed", False):
            self._render_pxe_answer_repositories()

    def _pxe_answer_repository_error(
        self, error: Exception, page_generation: int | None = None,
        window_generation: int | None = None,
    ) -> None:
        if page_generation is not None and (
            page_generation != self._server_status_page_generation or window_generation != self._page_generation
        ):
            return
        self._pxe_answer_repository_failed = True
        self.pxe_answer_result.set_text(self.tr("pxe_answer_repositories_error") + str(error))

    def _render_pxe_answer_repositories(self) -> None:
        rows = getattr(self, "_pxe_answer_remote_rows", []) + getattr(self, "_pxe_answer_s3_rows", [])
        self._pxe_answer_repository_rows = rows
        labels = self.tr('remote_job_select_repository').split('|') + [str(item.get("id")) for item in rows]
        self.pxe_answer_repository.set_model(Gtk.StringList.new(labels))
        self.pxe_answer_repository.set_selected(0)

    def _publish_pxe_answer(self, _button: Gtk.Button) -> None:
        import uuid as uuid_module
        source_index = self.pxe_answer_source.get_selected()
        source = ("upload", "url", "repository", "scp", "image_url", "repository_sidecar")[source_index] if source_index < 6 else ""
        value = self.pxe_answer_path.get_text().strip()
        job_id = self.pxe_answer_job_id.get_text().strip()
        request: dict[str, Any] = {"source": source}
        try:
            if source == "upload":
                if not value:
                    raise ValueError(self.tr("pxe_answer_local_path_required"))
                payload = Path(value).expanduser().read_bytes()
                if not 1 <= len(payload) <= 64 * 1024:
                    raise ValueError(self.tr("pxe_answer_size_invalid"))
                if not job_id:
                    try:
                        document = json.loads(payload)
                        if isinstance(document, dict):
                            job_id = str(document.get("job_id") or "")
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        pass
                if not job_id:
                    job_id = str(uuid_module.uuid4())
                request["answer_base64"] = base64.b64encode(payload).decode("ascii")
            elif source == "url":
                if not value or not job_id:
                    raise ValueError(self.tr("pxe_answer_url_and_job_required"))
                request["url"] = value
            elif source == "image_url":
                if not value:
                    raise ValueError("Enter a valid URL ending in <image_id>.manifest.json")
                request["manifest_url"] = value
                image_id = value.rsplit("/", 1)[-1].removesuffix(".manifest.json")
                if not image_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
                    raise ValueError(self.tr("remote_job_url_required"))
                request["image_id"] = image_id
                job_id = ""
            elif source == "repository_sidecar":
                selected = self.pxe_answer_repository.get_selected()
                rows = getattr(self, "_pxe_answer_repository_rows", [])
                if selected == 0 or selected - 1 >= len(rows) or not value:
                    raise ValueError(self.tr("pxe_answer_repository_fields_required"))
                if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
                    raise ValueError(self.tr("remote_job_url_required"))
                repository = rows[selected - 1]
                request["repository_id"] = repository.get("id")
                request["image_id"] = value
                job_id = ""
            elif source in {"repository", "scp"}:
                selected = self.pxe_answer_repository.get_selected()
                rows = getattr(self, "_pxe_answer_repository_rows", [])
                if selected == 0 or selected - 1 >= len(rows) or not value or not job_id:
                    raise ValueError(self.tr("pxe_answer_repository_fields_required"))
                repository = rows[selected - 1]
                if source == "scp" and repository.get("provider") != "sshfs":
                    raise ValueError(self.tr('remote_job_scp_sshfs_required'))
                request["repository_id"] = repository.get("id")
                request["source_path"] = value
            else:
                raise ValueError(self.tr('remote_job_source_required'))
        except (OSError, ValueError) as error:
            self.pxe_answer_result.set_text(self.tr("pxe_answer_publish_error") + str(error))
            return
        if source not in {"image_url", "repository_sidecar"}:
            request["job_id"] = job_id
        self.pxe_answer_result.set_text(self.tr("pxe_answer_publish_wait"))
        self._pxe_answer_action_generation = getattr(self, "_pxe_answer_action_generation", 0) + 1
        request_generation = self._pxe_answer_action_generation
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.api.submit(
            "publish_pxe_answer", request,
            on_success=lambda result: self._pxe_answer_published(result, page_generation, window_generation, request_generation, job_id),
            on_error=lambda error: self._pxe_answer_failed(error, page_generation, window_generation, request_generation, job_id),
        )

    def _pxe_answer_published(
        self, result: dict[str, Any], page_generation: int, window_generation: int,
        request_generation: int, requested_job_id: str,
    ) -> None:
        self._pxe_answer_action_results = getattr(self, "_pxe_answer_action_results", {})
        self._pxe_answer_action_results["publish:" + requested_job_id] = result
        if page_generation != self._server_status_page_generation or window_generation != self._page_generation or request_generation != getattr(self, "_pxe_answer_action_generation", None):
            return
        self._pxe_published_answer = result
        job_id = str(result.get("job_id") or requested_job_id)
        self.pxe_answer_revoke_id.set_text(job_id)
        message = str(result.get("message") or result)
        boot_script_url = result.get("boot_script_url")
        if isinstance(boot_script_url, str) and boot_script_url.startswith("http://"):
            message += "\n" + self.tr("http_https_url") + ": " + boot_script_url
        self.pxe_answer_result.set_text(message)
        self._refresh_pxe_passphrase_status()

    def _pxe_answer_failed(
        self, error: Exception, page_generation: int | None = None,
        window_generation: int | None = None, request_generation: int | None = None,
        job_id: str | None = None,
    ) -> None:
        self._pxe_answer_action_errors = getattr(self, "_pxe_answer_action_errors", {})
        self._pxe_answer_action_errors[job_id or "latest"] = str(error)
        if page_generation is not None and (
            page_generation != self._server_status_page_generation
            or window_generation != self._page_generation
            or request_generation != getattr(self, "_pxe_answer_action_generation", None)
        ):
            return
        self.pxe_answer_result.set_text(self.tr("pxe_answer_operation_error") + str(error))

    def _revoke_pxe_answer(self, _button: Gtk.Button) -> None:
        job_id = self.pxe_answer_revoke_id.get_text().strip()
        if not job_id:
            self.pxe_answer_result.set_text(self.tr("pxe_answer_revoke_id_required"))
            return
        self.pxe_answer_result.set_text(self.tr("pxe_answer_revoking"))
        self._pxe_answer_action_generation = getattr(self, "_pxe_answer_action_generation", 0) + 1
        request_generation = self._pxe_answer_action_generation
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.api.submit(
            "revoke_pxe_answer", {"job_id": job_id},
            on_success=lambda result: self._pxe_answer_revoked(result, page_generation, window_generation, request_generation, job_id),
            on_error=lambda error: self._pxe_answer_failed(error, page_generation, window_generation, request_generation, job_id),
        )

    def _pxe_answer_revoked(
        self, result: dict[str, Any], page_generation: int, window_generation: int,
        request_generation: int, job_id: str,
    ) -> None:
        self._pxe_answer_action_results = getattr(self, "_pxe_answer_action_results", {})
        self._pxe_answer_action_results["revoke:" + job_id] = result
        if page_generation != self._server_status_page_generation or window_generation != self._page_generation or request_generation != getattr(self, "_pxe_answer_action_generation", None) or self.pxe_answer_revoke_id.get_text().strip() != job_id:
            return
        self._pxe_published_answer = None
        self.pxe_answer_result.set_text(str(result.get("message") or result))
        self._refresh_pxe_passphrase_status()

    def _refresh_pxe_passphrase_status(self) -> None:
        self._pxe_passphrase_status_generation = getattr(self, "_pxe_passphrase_status_generation", 0) + 1
        request_generation = self._pxe_passphrase_status_generation
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.pxe_passphrase_status.set_text(self.tr("pxe_age_status_querying"))
        self.api.submit(
            "pxe_age_passphrase_status",
            on_success=lambda result: self._pxe_passphrase_status_loaded(result, request_generation, page_generation, window_generation),
            on_error=lambda error: self._pxe_passphrase_status_failed(error, request_generation, page_generation, window_generation),
        )

    def _pxe_passphrase_status_loaded(
        self, result: dict[str, Any], request_generation: int | None = None,
        page_generation: int | None = None, window_generation: int | None = None,
    ) -> None:
        self._pxe_passphrase_status_result = result
        if request_generation != getattr(self, "_pxe_passphrase_status_generation", None) or page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        if result.get("waiting"):
            self.pxe_passphrase_status.set_text(self.tr("pxe_age_worker_waiting"))
            self.pxe_passphrase.set_sensitive(True)
        elif result.get("submitted"):
            self.pxe_passphrase_status.set_text(self.tr("pxe_age_phrase_delivered"))
            self.pxe_passphrase.set_sensitive(False)
        elif result.get("available"):
            self.pxe_passphrase_status.set_text(self.tr("pxe_age_no_pending"))
            self.pxe_passphrase.set_sensitive(False)
        else:
            self.pxe_passphrase_status.set_text(self.tr("pxe_age_not_unattended_client"))
            self.pxe_passphrase.set_sensitive(False)

    def _pxe_passphrase_status_failed(
        self, error: Exception, request_generation: int | None = None,
        page_generation: int | None = None, window_generation: int | None = None,
    ) -> None:
        self._pxe_passphrase_status_errors = getattr(self, "_pxe_passphrase_status_errors", [])
        self._pxe_passphrase_status_errors.append(str(error))
        if request_generation != getattr(self, "_pxe_passphrase_status_generation", None) or page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        self.pxe_passphrase_status.set_text(self.tr("pxe_age_status_failed_prefix") + str(error))
        self.pxe_passphrase.set_sensitive(False)

    def _submit_pxe_passphrase(self, _button: Gtk.Button) -> None:
        passphrase = self.pxe_passphrase.get_text()
        if not passphrase:
            self.pxe_passphrase_status.set_text(self.tr("pxe_age_phrase_required"))
            return
        self._pxe_passphrase_submit_generation = getattr(self, "_pxe_passphrase_submit_generation", 0) + 1
        request_generation = self._pxe_passphrase_submit_generation
        page_generation = self._server_status_page_generation
        window_generation = self._server_window_page_generation
        self.pxe_passphrase.set_sensitive(False)
        self.api.submit(
            "provide_pxe_age_passphrase", {"passphrase": passphrase},
            on_success=lambda result: self._pxe_passphrase_submitted(result, request_generation, page_generation, window_generation),
            on_error=lambda error: self._pxe_passphrase_submit_failed(error, request_generation, page_generation, window_generation),
        )

    def _pxe_passphrase_submitted(
        self, result: dict[str, Any], request_generation: int | None = None,
        page_generation: int | None = None, window_generation: int | None = None,
    ) -> None:
        self._pxe_passphrase_submit_result = result
        if request_generation != getattr(self, "_pxe_passphrase_submit_generation", None) or page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        self.pxe_passphrase.set_text("")
        self.pxe_passphrase_status.set_text(str(result.get("message") or result))
        self._refresh_pxe_passphrase_status()

    def _pxe_passphrase_submit_failed(
        self, error: Exception, request_generation: int | None = None,
        page_generation: int | None = None, window_generation: int | None = None,
    ) -> None:
        self._pxe_passphrase_submit_errors = getattr(self, "_pxe_passphrase_submit_errors", [])
        self._pxe_passphrase_submit_errors.append(str(error))
        if request_generation != getattr(self, "_pxe_passphrase_submit_generation", None) or page_generation != self._server_status_page_generation or window_generation != self._page_generation:
            return
        self.pxe_passphrase.set_sensitive(True)
        self.pxe_passphrase_status.set_text(self.tr("pxe_age_delivery_failed_prefix") + str(error))

    def _server_status_part(
        self, key: str, value: dict[str, Any], generation: int | None = None
    ) -> None:
        if generation is not None and generation != self._server_status_refresh_generation:
            return
        self.server_status_parts[key] = value
        if set(self.server_status_parts) != {"status", "pxe", "interfaces"}:
            return
        status = self.server_status_parts["status"]
        pxe = self.server_status_parts["pxe"]
        interfaces = self.server_status_parts["interfaces"].get("interfaces") or []
        self.server_interfaces = [
            item for item in interfaces
            if isinstance(item, dict) and item.get("interface") and item.get("address")
            and isinstance(item.get("prefix_length"), int)
        ]
        if hasattr(self, "server_interface"):
            labels = [self.tr("server_select_active_interface")] + [
                f"{item['interface']} · {item['address']}/{item['prefix_length']}" for item in self.server_interfaces
            ]
            self.server_interface.set_model(Gtk.StringList.new(labels))
            self.server_interface.set_selected(0)
        lines = [
            f"{self.tr('sys_host_label')}: {status.get('hostname', '—')}",
            f"{self.tr('sys_platform_label')}: {status.get('platform') or '—'}",
            f"{self.tr('sys_server_detail')}: {self.tr('sys_yes') if status.get('server_configured') else self.tr('sys_no')}",
            f"{self.tr('sys_pxe_label')}: {pxe}",
        ]
        lines.extend(f"{self.tr('sys_service_prefix')} {name}: {state}" for name, state in (status.get("services") or {}).items())
        lines.extend(f"{self.tr('sys_interface_prefix')} {item.get('interface')}: {item.get('address')}/{item.get('prefix_length')}" for item in interfaces)
        self.server_status.set_text("\n".join(lines))

    def _server_status_failed(self, error: Exception, generation: int | None = None) -> None:
        if generation is not None and generation != self._server_status_refresh_generation:
            return
        self.server_status.set_text(self.tr("server_status_failed_prefix") + str(error))

    def _append_local_network_setup(self, *, visible: bool = True) -> None:
        """Build a reusable local-Live network setup section for remote workflows."""
        page_generation = self._page_generation
        group = Adw.PreferencesGroup(
            title=self.tr("network_ipv4_group"),
            description=self.tr("network_ipv4_description"),
        )
        self.page_body.append(group)
        self.local_network_profile = Adw.ComboRow(title=self.tr("network_active_profile"))
        self.local_network_profile.set_model(Gtk.StringList.new([self.tr("network_select_profile")]))
        group.add(self.local_network_profile)
        self.local_network_interface = Adw.ComboRow(title=self.tr("network_associated_ipv4"))
        self.local_network_interface.set_model(Gtk.StringList.new([self.tr("network_select_interface")]))
        group.add(self.local_network_interface)
        self.local_network_method = Adw.ComboRow(title=self.tr("network_method"))
        self.local_network_method.set_model(Gtk.StringList.new([self.tr("network_dhcp_auto"), self.tr("network_manual_static")]))
        group.add(self.local_network_method)
        self.local_network_address = Adw.EntryRow(title=self.tr("network_address"))
        group.add(self.local_network_address)
        self.local_network_prefix = Adw.EntryRow(title=self.tr("network_prefix_cidr"))
        group.add(self.local_network_prefix)
        self.local_network_gateway = Adw.EntryRow(title=self.tr("network_gateway_optional"))
        group.add(self.local_network_gateway)
        self.local_network_dns = Adw.EntryRow(title=self.tr("network_dns_comma_separated"))
        group.add(self.local_network_dns)
        self.local_network_result = Gtk.Label(label="", xalign=0)
        self.local_network_result.set_wrap(True)
        result_row = Adw.ActionRow(title=self.tr("client_result"))
        result_row.add_suffix(self.local_network_result)
        group.add(result_row)
        apply = Gtk.Button(label=self.tr("network_apply_rollback"))
        apply.connect("clicked", self._apply_local_network_setup)
        apply_row = Adw.ActionRow(title=self.tr("network_ipv4_group"))
        apply_row.add_suffix(apply)
        apply_row.set_activatable_widget(apply)
        group.add(apply_row)
        self.local_network_method.connect("notify::selected", self._local_network_method_changed)
        self.local_network_profile.connect("notify::selected", self._local_network_profile_changed)
        self.local_network_profiles = []
        self.local_network_devices = []
        self.local_network_device_records = []
        self.local_network_profile.set_selected(0)
        self.local_network_method.set_selected(0)
        self._local_network_method_changed(self.local_network_method, None)
        self.local_network_group = group
        self.local_network_group.set_visible(visible)
        self._local_network_page_generation = page_generation
        self._local_network_loaded = False
        if visible:
            self._load_local_network_setup()

    def _load_local_network_setup(self) -> None:
        if getattr(self, "_local_network_loaded", False):
            return
        self._local_network_loaded = True
        page_generation = getattr(self, "_local_network_page_generation", self._page_generation)
        self.api.submit(
            "network_connection_profiles",
            on_success=lambda result: self._populate_local_network_profiles(result)
            if page_generation == self._page_generation else None,
            on_error=lambda error: self._local_network_failed(error, page_generation)
            if page_generation == self._page_generation else None,
        )
        self.api.submit(
            "network_devices",
            on_success=lambda result: self._populate_local_network_devices(result)
            if page_generation == self._page_generation else None,
            on_error=lambda error: self._local_network_failed(error, page_generation)
            if page_generation == self._page_generation else None,
        )

    def _set_local_network_setup_visible(self, visible: bool) -> None:
        group = getattr(self, "local_network_group", None)
        if group is None:
            return
        group.set_visible(visible)
        if visible:
            self._load_local_network_setup()

    def _populate_local_network_profiles(self, result: dict[str, Any]) -> None:
        self.local_network_profiles = [
            item for item in result.get("profiles", [])
            if isinstance(item, dict) and item.get("uuid")
        ]
        labels = [self.tr("network_select_profile")] + [
            f"{item.get('name') or item['uuid']} · {item.get('interface_name') or item.get('device') or self.tr('network_select_interface')}"
            for item in self.local_network_profiles
        ]
        self.local_network_profile.set_model(Gtk.StringList.new(labels))
        self.local_network_profile.set_selected(0)
        self._update_local_network_devices()

    def _populate_local_network_devices(self, result: dict[str, Any]) -> None:
        self.local_network_devices = [
            item for item in result.get("devices", [])
            if isinstance(item, dict) and item.get("interface")
        ]
        self._update_local_network_devices()

    def _local_network_profile_changed(self, _row: Adw.ComboRow, _pspec: Any) -> None:
        self._update_local_network_devices()

    def _update_local_network_devices(self) -> None:
        index = self.local_network_profile.get_selected()
        profile = self.local_network_profiles[index - 1] if 0 < index <= len(self.local_network_profiles) else None
        bound = (profile.get("interface_name") or profile.get("device")) if profile else None
        records = [item for item in self.local_network_devices if not bound or item.get("interface") == bound]
        self.local_network_device_records = records
        labels = [self.tr("network_select_interface")] + [
            f"{item['interface']} · {item.get('operstate') or ('UP' if item.get('up') else 'DOWN')}"
            for item in records
        ]
        self.local_network_interface.set_model(Gtk.StringList.new(labels))
        self.local_network_interface.set_selected(0)

    def _local_network_method_changed(self, _row: Adw.ComboRow, _pspec: Any) -> None:
        manual = self.local_network_method.get_selected() == 1
        for row in (self.local_network_address, self.local_network_prefix, self.local_network_gateway, self.local_network_dns):
            row.set_visible(manual)

    def _apply_local_network_setup(self, _button: Gtk.Button) -> None:
        import ipaddress
        profile_index = self.local_network_profile.get_selected()
        device_index = self.local_network_interface.get_selected()
        if profile_index == 0 or profile_index > len(self.local_network_profiles) or device_index == 0 or device_index > len(self.local_network_device_records):
            self.local_network_result.set_text(self.tr("network_select_profile_active"))
            return
        profile = self.local_network_profiles[profile_index - 1]
        device = self.local_network_device_records[device_index - 1]
        bound = profile.get("interface_name") or profile.get("device")
        if bound and bound != device.get("interface"):
            self.local_network_result.set_text(self.tr("network_profile_active_match"))
            return
        method = "manual" if self.local_network_method.get_selected() == 1 else "auto"
        params = {
            "uuid": profile["uuid"], "interface": device["interface"], "method": method,
            "address": None, "prefix_length": None, "gateway": None, "dns": [],
            "rollback_timeout": 120,
        }
        if method == "manual":
            try:
                address = ipaddress.IPv4Address(self.local_network_address.get_text().strip())
                prefix = int(self.local_network_prefix.get_text().strip())
                if not 1 <= prefix <= 30:
                    raise ValueError(self.tr("network_prefix_range_error"))
                gateway_text = self.local_network_gateway.get_text().strip()
                gateway = ipaddress.IPv4Address(gateway_text) if gateway_text else None
                dns = [str(ipaddress.IPv4Address(value.strip())) for value in self.local_network_dns.get_text().split(",") if value.strip()]
            except ValueError as exc:
                self.local_network_result.set_text(self.tr("network_invalid_address_settings_prefix") + str(exc))
                return
            params.update(address=str(address), prefix_length=prefix, gateway=str(gateway) if gateway else None, dns=dns)
        page_generation = self._page_generation
        self.local_network_result.set_text(self.tr("network_apply_checkpoint"))
        self.api.submit(
            "apply_network_profile", params,
            on_success=lambda result: self._local_network_applied(result, page_generation)
            if page_generation == self._page_generation else None,
            on_error=lambda error: self._local_network_failed(error, page_generation)
            if page_generation == self._page_generation else None,
        )

    def _local_network_applied(self, result: dict[str, Any], page_generation: int) -> None:
        if page_generation != self._page_generation:
            return
        self.local_network_result.set_text(str(result.get("message") or self.tr("network_applied_verified")))
        self.api.submit(
            "network_connection_profiles",
            on_success=lambda response: self._populate_local_network_profiles(response)
            if page_generation == self._page_generation else None,
            on_error=lambda error: self._local_network_failed(error, page_generation)
            if page_generation == self._page_generation else None,
        )
        self.api.submit(
            "network_devices",
            on_success=lambda response: self._populate_local_network_devices(response)
            if page_generation == self._page_generation else None,
            on_error=lambda error: self._local_network_failed(error, page_generation)
            if page_generation == self._page_generation else None,
        )

    def _local_network_failed(self, error: Exception, page_generation: int) -> None:
        if page_generation != self._page_generation:
            return
        self.local_network_result.set_text(self.tr("network_operation_failed_prefix") + str(error))

    def _show_remote_jobs_page(self) -> None:
        self._remote_jobs_page_generation = getattr(self, "_remote_jobs_page_generation", 0) + 1
        page_generation = self._remote_jobs_page_generation
        def render(item: dict[str, Any]) -> tuple[str, ...]:
            clients = item.get("clients") or {}
            return (
                item.get("job_id") or "—", item.get("operation") or "—",
                item.get("source_device") if item.get("operation") == "clone" else item.get("image_id") or "—",
                item.get("target_type") or "—", item.get("transport") or "—",
                item.get("job_state") or "—",
                ", ".join(f"{mac}: {state.get('state', '—')}" for mac, state in clients.items()) or self.tr('remote_job_no_clients'),
                item.get("event_count") or 0,
            )
        self._append_local_network_setup()
        pxe_admin = Gtk.Button(label=self.tr("pxe_services"))
        pxe_admin.connect("clicked", lambda _button: self._select_page(None, "server"))
        pxe_admin_row = Adw.ActionRow(
            title=self.tr("server_admin_description"),
            subtitle=self.tr("pxe_description"),
        )
        pxe_admin_row.add_suffix(pxe_admin)
        pxe_admin_row.set_activatable_widget(pxe_admin)
        pxe_admin_group = Adw.PreferencesGroup(title=self.tr("pxe_services"))
        pxe_admin_group.add(pxe_admin_row)
        self.page_body.append(pxe_admin_group)
        self._history_page(self.tr('remote_job_history_description'), (self.tr("repo_identifier"),) + tuple(self.tr(key) for key in ("remote_job_history_column_operation", "remote_job_history_column_image_source", "remote_job_history_column_destination", "remote_job_history_column_transport", "deployment_history_column_status", "deployment_history_column_clients", "deployment_history_column_events")), "deployment_jobs", "jobs", render)
        title = Gtk.Label(label=self.tr('remote_job_create_import_title'), xalign=0)
        title.add_css_class("heading")
        self.page_body.append(title)

        # The visual builder is the normal path; JSON remains available for
        # advanced schemas and exact import/export round-tripping.
        create_heading = Gtk.Label(label=self.tr('remote_job_definition'))
        create_heading.add_css_class("heading")
        create_heading.set_xalign(0)
        self.page_body.append(create_heading)
        self.remote_job_form = {}
        self.remote_job_form_rows = {}
        self._remote_job_wizard_step = 0
        self.remote_job_wizard_groups = [
            Adw.PreferencesGroup(title=self.tr("remote_job_wizard_step1")),
            Adw.PreferencesGroup(title=self.tr("remote_job_wizard_step2")),
            Adw.PreferencesGroup(title=self.tr("remote_job_wizard_review")),
        ]
        for wizard_group in self.remote_job_wizard_groups:
            self.page_body.append(wizard_group)
        field_stage = {
            "operation": 0, "target_type": 0, "transport": 0, "boot_method": 0,
            "admission_mode": 0, "image_id": 0, "image_url": 0,
            "source_device": 0, "repository_id": 0,
            "authorized_clients": 1, "target_bindings": 1, "network_interface": 1,
            "start_policy": 1, "expected_clients": 1,
            "post_action": 1,
        }

        def add_form_dropdown(name: str, label: str, options: list[str]) -> None:
            widget = Gtk.DropDown.new_from_strings(options)
            row = Adw.ActionRow(title=label)
            row.add_suffix(widget)
            row.set_activatable_widget(widget)
            self.remote_job_wizard_groups[field_stage[name]].add(row)
            self.remote_job_form[name] = widget
            self.remote_job_form_rows[name] = row
            widget.connect("notify::selected", self._remote_job_form_changed)

        def add_form_entry(name: str, label: str, placeholder: str = "") -> None:
            widget = Gtk.Entry()
            widget.set_hexpand(True)
            if placeholder:
                widget.set_placeholder_text(placeholder)
            row = Adw.ActionRow(title=label)
            row.add_suffix(widget)
            row.set_activatable_widget(widget)
            self.remote_job_wizard_groups[field_stage[name]].add(row)
            self.remote_job_form[name] = widget
            self.remote_job_form_rows[name] = row
            widget.connect("changed", self._remote_job_form_changed)

        add_form_dropdown("operation", self.tr("remote_job_history_column_operation"), [self.tr("remote_job_form_restore"), self.tr("remote_job_form_save"), self.tr("remote_job_form_clone")])
        add_form_dropdown("target_type", self.tr("remote_job_history_column_destination"), [self.tr("remote_job_form_disk"), self.tr("remote_job_form_partition"), self.tr("remote_job_form_logical_volume")])
        add_form_dropdown("transport", self.tr("remote_job_history_column_transport"), [self.tr("remote_job_form_automatic"), self.tr("remote_job_form_unicast"), self.tr("remote_job_form_multicast")])
        add_form_dropdown("boot_method", "Live boot method", ["ISO / USB", "PXE"])
        add_form_dropdown("admission_mode", "PXE deployment mode", ["Interactive", "Unattended"])
        add_form_entry("image_id", self.tr("remote_job_history_column_image_source"), self.tr("remote_job_form_image_placeholder"))
        add_form_entry("image_url", self.tr("http_https_url"), self.tr("http_https_url"))
        add_form_entry("source_device", self.tr("remote_job_form_clone_source"), self.tr("remote_job_form_clone_placeholder"))
        add_form_entry("repository_id", self.tr("remote_job_repository"), self.tr("remote_job_form_repository_placeholder"))
        add_form_entry("authorized_clients", self.tr("remote_job_form_authorized_clients"), self.tr("remote_job_form_clients_placeholder"))
        add_form_entry("target_bindings", self.tr("remote_job_form_target_bindings"), self.tr("remote_job_form_target_bindings_placeholder"))
        self.remote_network_devices = []
        self.remote_network_ipv4 = []
        self.remote_network_interface_records = []
        network_interface_widget = Gtk.DropDown.new_from_strings([self.tr("network_select_interface")])
        network_interface_row = Adw.ActionRow(title=self.tr("remote_job_form_network_interface"))
        network_interface_row.add_suffix(network_interface_widget)
        network_interface_row.set_activatable_widget(network_interface_widget)
        self.remote_job_wizard_groups[field_stage["network_interface"]].add(network_interface_row)
        self.remote_job_form["network_interface"] = network_interface_widget
        self.remote_job_form_rows["network_interface"] = network_interface_row
        network_interface_widget.connect("notify::selected", self._remote_job_form_changed)
        add_form_dropdown("start_policy", self.tr("remote_job_form_start_policy"), [self.tr("remote_job_form_manual"), self.tr("remote_job_form_expected_policy"), self.tr("remote_job_form_automatic")])
        add_form_entry("expected_clients", self.tr("remote_job_form_expected_clients"), self.tr("remote_job_form_expected_placeholder"))
        add_form_dropdown("post_action", self.tr("remote_job_form_post_action"), [self.tr("remote_job_form_none"), self.tr("remote_job_form_reboot"), self.tr("remote_job_form_poweroff")])
        self.remote_job_review = Gtk.Label(label="", xalign=0)
        self.remote_job_review.set_wrap(True)
        self.remote_job_review.set_selectable(True)
        review_row = Adw.ActionRow(title=self.tr("remote_job_wizard_review"))
        review_row.add_suffix(self.remote_job_review)
        self.remote_job_wizard_groups[2].add(review_row)
        self.remote_job_form["confirm_destructive"] = Gtk.CheckButton()
        confirm_row = Adw.ActionRow(title=self.tr("remote_job_form_confirm_destructive"))
        confirm_row.add_suffix(self.remote_job_form["confirm_destructive"])
        confirm_row.set_activatable_widget(self.remote_job_form["confirm_destructive"])
        self.remote_job_wizard_groups[2].add(confirm_row)
        self.remote_job_form_rows["confirm_destructive"] = confirm_row
        self.remote_job_form["confirm_destructive"].connect("toggled", self._remote_job_form_changed)

        self.remote_job_wizard_status = Gtk.Label(label="", xalign=0)
        self.remote_job_wizard_status.set_wrap(True)
        self.page_body.append(self.remote_job_wizard_status)
        wizard_nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.page_body.append(wizard_nav)
        self.remote_job_wizard_back = Gtk.Button(label=self.tr("remote_job_wizard_back"))
        self.remote_job_wizard_back.connect("clicked", lambda _button: self._set_remote_job_wizard_step(self._remote_job_wizard_step - 1))
        wizard_nav.append(self.remote_job_wizard_back)
        self.remote_job_wizard_next = Gtk.Button(label=self.tr("remote_job_wizard_next"))
        self.remote_job_wizard_next.add_css_class("suggested-action")
        self.remote_job_wizard_next.connect("clicked", self._advance_remote_job_wizard)
        wizard_nav.append(self.remote_job_wizard_next)
        self.remote_job_wizard = ProgressiveWizard(
            {f"step{index}": group for index, group in enumerate(self.remote_job_wizard_groups)},
            self.remote_job_wizard_status, self.remote_job_wizard_back,
            self.remote_job_wizard_next, self.tr,
        )
        create = Gtk.Button(label=self.tr("remote_job_save_definition"))
        create.connect("clicked", self._create_remote_job_from_form)
        create_row = Adw.ActionRow(title=self.tr("remote_job_save_definition"), subtitle=self.tr("remote_job_form_save_subtitle"))
        create_row.add_suffix(create)
        create_row.set_activatable_widget(create)
        self.remote_job_wizard_groups[2].add(create_row)

        advanced = Gtk.Expander(label=self.tr("remote_job_form_advanced_json"))
        self.page_body.append(advanced)
        advanced_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.remote_job_json = Gtk.TextView()
        self.remote_job_json.set_monospace(True)
        self.remote_job_json.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.remote_job_json.set_size_request(-1, 180)
        advanced_box.append(self.remote_job_json)
        advanced_save = Gtk.Button(label=self.tr("remote_job_validate_save_json"))
        advanced_save.connect("clicked", self._create_remote_job)
        advanced_box.append(advanced_save)
        advanced.set_child(advanced_box)
        self._remote_job_form_id = None
        import_group = Adw.PreferencesGroup(title=self.tr('remote_job_import_definition'))
        self.page_body.append(import_group)
        self.remote_import_source = Gtk.DropDown.new_from_strings(self.tr('remote_job_import_sources').split('|'))
        source_row = Adw.ActionRow(title=self.tr('remote_job_import_source'))
        source_row.add_suffix(self.remote_import_source)
        source_row.set_activatable_widget(self.remote_import_source)
        import_group.add(source_row)
        self.remote_import_path = Gtk.Entry()
        self.remote_import_path.set_placeholder_text(self.tr('remote_job_import_path_placeholder'))
        path_row = Adw.ActionRow(title=self.tr('remote_job_path_url'))
        path_row.add_suffix(self.remote_import_path)
        path_row.set_activatable_widget(self.remote_import_path)
        import_group.add(path_row)
        self.remote_import_repository = Gtk.DropDown.new_from_strings([self.tr('remote_job_select_repository')])
        repository_row = Adw.ActionRow(title=self.tr('remote_job_repository'))
        repository_row.add_suffix(self.remote_import_repository)
        repository_row.set_activatable_widget(self.remote_import_repository)
        import_group.add(repository_row)
        import_job = Gtk.Button(label=self.tr('remote_job_import_validate'))
        import_job.connect("clicked", self._import_remote_job)
        import_row = Adw.ActionRow(title=self.tr('remote_job_import_definition'))
        import_row.add_suffix(import_job)
        import_row.set_activatable_widget(import_job)
        import_group.add(import_row)
        action_group = Adw.PreferencesGroup(title=self.tr('remote_job_deployment_service'))
        self.page_body.append(action_group)
        self.remote_job_select = Gtk.DropDown.new_from_strings(self.tr('remote_job_loading').split('|'))
        job_row = Adw.ActionRow(title=self.tr('remote_job_remote_job'))
        job_row.add_suffix(self.remote_job_select)
        job_row.set_activatable_widget(self.remote_job_select)
        action_group.add(job_row)
        self.remote_job_action = Gtk.DropDown.new_from_strings(self.tr('remote_job_actions').split('|'))
        action_row = Adw.ActionRow(title=self.tr('remote_job_action'))
        action_row.add_suffix(self.remote_job_action)
        action_row.set_activatable_widget(self.remote_job_action)
        action_group.add(action_row)
        self.remote_job_confirmation = Gtk.Entry()
        self.remote_job_confirmation.set_placeholder_text(self.tr('remote_job_confirmation_placeholder'))
        confirmation_row = Adw.ActionRow(title=self.tr('remote_job_confirmation'))
        confirmation_row.add_suffix(self.remote_job_confirmation)
        confirmation_row.set_activatable_widget(self.remote_job_confirmation)
        action_group.add(confirmation_row)
        self.remote_job_passphrase = Gtk.PasswordEntry()
        passphrase_row = Adw.ActionRow(title=self.tr("one_time_age_passphrase"))
        passphrase_row.add_suffix(self.remote_job_passphrase)
        passphrase_row.set_activatable_widget(self.remote_job_passphrase)
        action_group.add(passphrase_row)
        run_action = Gtk.Button(label=self.tr('remote_job_execute_action'))
        run_action.connect("clicked", self._run_remote_job_action)
        run_row = Adw.ActionRow(title=self.tr('remote_job_execute'))
        run_row.add_suffix(run_action)
        run_row.set_activatable_widget(run_action)
        action_group.add(run_row)
        self.remote_job_result = Gtk.Label(label=self.tr('remote_job_no_action'), xalign=0)
        self.remote_job_result.set_wrap(True)
        self.remote_job_result.set_selectable(True)
        result_row = Adw.ActionRow(title=self.tr('remote_job_result'))
        result_row.add_suffix(self.remote_job_result)
        action_group.add(result_row)
        self._set_remote_job_wizard_step(0)
        self._remote_job_form_changed()
        self.api.submit(
            "network_devices",
            on_success=lambda result, generation=page_generation: self._populate_remote_network_devices(result, generation),
            on_error=lambda error, generation=page_generation: self.remote_job_result.set_text(str(error))
            if generation == self._remote_jobs_page_generation else None,
        )
        self.api.submit(
            "network_interfaces",
            on_success=lambda result, generation=page_generation: self._populate_remote_network_ipv4(result, generation),
            on_error=lambda error, generation=page_generation: self.remote_job_result.set_text(str(error))
            if generation == self._remote_jobs_page_generation else None,
        )
        self._remote_jobs = []
        self._remote_import_remote_rows = []
        self._remote_import_s3_rows = []
        self._remote_import_pending_parts = {"remote", "s3"}
        self._remote_import_failed = False
        self.api.submit(
            "deployment_jobs",
            on_success=lambda response: self._populate_remote_job_controls(response)
            if page_generation == self._remote_jobs_page_generation else None,
            on_error=lambda error: self._history_failed(error)
            if page_generation == self._remote_jobs_page_generation else None,
        )
        self.api.submit(
            "remote_repositories",
            on_success=lambda response: self._populate_remote_import_repositories(response, page_generation=page_generation)
            if page_generation == self._remote_jobs_page_generation else None,
            on_error=lambda error: self._remote_import_part_failed("remote", error, page_generation)
            if page_generation == self._remote_jobs_page_generation else None,
        )
        self.api.submit(
            "s3_repositories",
            on_success=lambda response: self._populate_remote_import_s3_repositories(response, page_generation=page_generation)
            if page_generation == self._remote_jobs_page_generation else None,
            on_error=lambda error: self._remote_import_part_failed("s3", error, page_generation)
            if page_generation == self._remote_jobs_page_generation else None,
        )

    def _populate_remote_job_controls(self, response: dict[str, Any]) -> None:
        # Keep the backing list and dropdown positions identical: action handlers
        # resolve the selected row by index, so entries without an ID must be excluded.
        self._remote_jobs = [
            item for item in response.get("jobs", [])
            if isinstance(item, dict) and isinstance(item.get("job_id"), str) and item.get("job_id").strip()
        ]
        labels = self.tr('remote_job_select_job').split('|') + [
            f"{item.get('job_id')} · {item.get('job_state')}" for item in self._remote_jobs
        ]
        self.remote_job_select.set_model(Gtk.StringList.new(labels))
        self.remote_job_select.set_selected(0)

    def _populate_remote_import_repositories(
        self, response: dict[str, Any], *, page_generation: int | None = None
    ) -> None:
        self._remote_import_remote_rows = [
            item for item in response.get("repositories", [])
            if isinstance(item, dict) and item.get("mounted") and item.get("verified")
        ]
        if page_generation is None:
            self._render_remote_import_repositories()
        else:
            self._remote_import_repository_part_loaded("remote", page_generation)

    def _populate_remote_import_s3_repositories(
        self, response: dict[str, Any], *, page_generation: int | None = None
    ) -> None:
        self._remote_import_s3_rows = [
            item for item in response.get("repositories", [])
            if isinstance(item, dict) and item.get("mounted") and item.get("verified")
        ]
        if page_generation is None:
            self._render_remote_import_repositories()
        else:
            self._remote_import_repository_part_loaded("s3", page_generation)

    def _remote_import_repository_part_loaded(self, part: str, page_generation: int) -> None:
        if page_generation != self._remote_jobs_page_generation:
            return
        pending = getattr(self, "_remote_import_pending_parts", set())
        pending.discard(part)
        if not pending and not getattr(self, "_remote_import_failed", False):
            self._render_remote_import_repositories()

    def _remote_import_part_failed(self, part: str, error: Exception, page_generation: int) -> None:
        if page_generation != self._remote_jobs_page_generation:
            return
        self._remote_import_failed = True
        pending = getattr(self, "_remote_import_pending_parts", set())
        pending.discard(part)
        self._history_failed(error)

    def _render_remote_import_repositories(self) -> None:
        rows = getattr(self, "_remote_import_remote_rows", []) + getattr(self, "_remote_import_s3_rows", [])
        self._remote_import_rows = rows
        self.remote_import_repository.set_model(Gtk.StringList.new(
            [self.tr("repo_select_repository")] + [str(item.get("id")) for item in rows]
        ))
        self.remote_import_repository.set_selected(0)

    def _refresh_remote_network_interface_options(self) -> None:
        ipv4_by_interface: dict[str, str] = {}
        for item in self.remote_network_ipv4:
            name = item.get("interface")
            address = item.get("address")
            if isinstance(name, str) and isinstance(address, str):
                ipv4_by_interface.setdefault(name, address)
        self.remote_network_interface_records = [
            {**item, "ipv4": ipv4_by_interface.get(item.get("interface"))}
            for item in self.remote_network_devices
            if item.get("up") and ipv4_by_interface.get(item.get("interface"))
        ]
        labels = [self.tr("network_select_interface")] + [
            item["interface"] + " · " + item["ipv4"] + (" · multicast" if item.get("multicast") else "")
            for item in self.remote_network_interface_records
        ]
        self.remote_job_form["network_interface"].set_model(Gtk.StringList.new(labels))
        self.remote_job_form["network_interface"].set_selected(0)

    def _populate_remote_network_devices(self, result: dict[str, Any], page_generation: int) -> None:
        if page_generation != self._remote_jobs_page_generation:
            return
        self.remote_network_devices = [
            item for item in result.get("devices", [])
            if isinstance(item, dict) and isinstance(item.get("interface"), str)
        ]
        self._refresh_remote_network_interface_options()

    def _populate_remote_network_ipv4(self, result: dict[str, Any], page_generation: int) -> None:
        if page_generation != self._remote_jobs_page_generation:
            return
        self.remote_network_ipv4 = [
            item for item in result.get("interfaces", []) if isinstance(item, dict)
        ]
        self._refresh_remote_network_interface_options()

    def _remote_job_form_value(self, name: str) -> str:
        widget = self.remote_job_form[name]
        if name == "network_interface":
            selected = widget.get_selected()
            if 0 < selected <= len(self.remote_network_interface_records):
                return self.remote_network_interface_records[selected - 1]["interface"]
            return ""
        if isinstance(widget, Gtk.DropDown):
            options = {
                "operation": ("restore", "save", "clone"),
                "target_type": ("disk", "partition", "logical_volume"),
                "transport": ("auto", "unicast", "multicast"),
                "boot_method": ("iso", "pxe"),
                "admission_mode": ("interactive", "unattended"),
                "start_policy": ("manual", "expected_clients", "automatic"),
                "post_action": ("none", "reboot", "poweroff"),
            }
            values = options[name]
            selected = widget.get_selected()
            return values[selected] if selected < len(values) else values[0]
        return widget.get_text().strip()

    def _remote_job_form_payload(self, *, review: bool = False) -> dict[str, Any]:
        from feclora.deployment.job_builder import build_job_definition

        if self._remote_job_form_id is None:
            from uuid import uuid4
            self._remote_job_form_id = str(uuid4())
        values = {name: self._remote_job_form_value(name) for name in (
            "operation", "target_type", "transport", "boot_method", "admission_mode",
            "image_id", "image_url", "source_device", "repository_id", "authorized_clients",
            "target_bindings", "network_interface", "start_policy",
            "expected_clients", "post_action",
        )}
        if values["operation"] != "restore":
            values["transport"] = "unicast"
            values["image_url"] = ""
        if values["image_url"]:
            values["repository_id"] = ""
        if values["boot_method"] == "pxe":
            def optional_limit(widget_name):
                widget = getattr(self, widget_name, None)
                raw = widget.get_text().strip() if widget is not None else ""
                if not raw:
                    return None
                try:
                    return int(raw)
                except ValueError as exc:
                    raise ValueError(f"{widget_name} must be an integer") from exc
            values["max_clients"] = optional_limit("pxe_max_clients")
            values["max_duration_seconds"] = optional_limit("pxe_max_duration")
            values["network_interface"] = "auto"
            values["authorized_clients"] = ""
            values["target_bindings"] = ""
        else:
            selected = self.remote_job_form["network_interface"].get_selected()
            if not 0 < selected <= len(self.remote_network_interface_records):
                raise ValueError(self.tr("remote_job_form_interface_placeholder"))
            interface = self.remote_network_interface_records[selected - 1]
            if not interface.get("up") or not interface.get("ipv4"):
                raise ValueError(self.tr("remote_job_form_interface_placeholder"))
            if values["transport"] == "multicast" and not interface.get("multicast"):
                raise ValueError(self.tr("remote_job_form_interface_placeholder"))
        return build_job_definition(
            **values,
            # Review can preview a destructive job before explicit confirmation.
            # The create path never uses this preview-only bypass.
            confirm_destructive=(
                self.remote_job_form["confirm_destructive"].get_active() or review
            ),
            job_id=self._remote_job_form_id,
        )

    def _advance_remote_job_wizard(self, _button: Gtk.Button) -> None:
        def validate_clients_and_bindings() -> str | None:
            try:
                self._remote_job_form_payload(review=True)
            except Exception as error:
                return self.tr("remote_job_form_required") + str(error)
            return None

        validate = validate_clients_and_bindings if self._remote_job_wizard_step == 1 else None
        self.remote_job_wizard.advance(validate)
        self._remote_job_wizard_step = self.remote_job_wizard.step
        if self._remote_job_wizard_step == 2:
            self._refresh_remote_job_review()

    def _set_remote_job_wizard_step(self, step: int) -> None:
        self.remote_job_wizard.configure(
            (("step0",), ("step1",), ("step2",)), step=step
        )
        self._remote_job_wizard_step = self.remote_job_wizard.step
        self.remote_job_wizard_next.set_label(
            self.tr("remote_job_wizard_review")
            if self._remote_job_wizard_step == 1
            else self.tr("remote_job_wizard_next")
        )
        if self._remote_job_wizard_step == 2:
            self._refresh_remote_job_review()

    def _refresh_remote_job_review(self) -> None:
        try:
            payload = self._remote_job_form_payload(review=True)
            clients = payload["authorized_clients"]
            bindings = payload.get("target_bindings") or {}
            lines = [
                f"Operation: {payload['operation']} · Target: {payload['target_type']}",
                f"Image: {payload.get('image_id') or '—'} · Source: {payload.get('image_url') or payload.get('repository_id') or 'default repository'}",
                f"Transport: {payload['transport'].title()} · Start policy: {payload['start_policy']}",
                f"Boot method: {payload['boot_method']} · Admission: {payload.get('admission_mode') or 'cohort'}",
                f"Network interface: {payload.get('network_interface') or '—'}",
                f"Post-action: {payload.get('post_action') or 'none'}",
                f"Authorized Clients: {len(clients)}",
            ]
            if payload["transport"] == "auto":
                lines.append("AUTOMATIC: one Client uses TCP; multiple Clients use UDPcast only when every receiver passes a live multicast probe, otherwise all use bounded TCP streams.")
            elif payload["transport"] == "multicast":
                lines.append("MULTICAST: UDPcast sends one shared image stream; the Client selects its receive interface automatically.")
            if payload["operation"] == "clone":
                lines.append(f"Server source device: {payload.get('source_device') or '—'}")
            for mac in clients:
                binding = bindings.get(mac)
                if binding:
                    identity = " / ".join(str(binding.get(key)) for key in ("wwn", "serial", "partuuid") if binding.get(key))
                    lines.append(f"• {mac} → {identity}")
                else:
                    lines.append(f"• {mac} → interactive local target selection")
            if payload["operation"] in {"restore", "clone"}:
                lines.append("DESTRUCTIVE: destination data will be overwritten; each Client must pass local preflight and READY confirmation.")
            if payload["boot_method"] == "pxe":
                lines.append(f"PXE admission limits: {payload.get('max_clients')} Clients / {payload.get('max_duration_seconds')} seconds")
                lines.append("PXE uses dynamic admission; MAC addresses are not pre-authorized.")
                if payload["admission_mode"] == "unattended":
                    lines.append("UNATTENDED: each Client must find exactly one compatible internal whole disk.")
            elif payload["start_policy"] == "automatic":
                lines.append("AUTOMATIC: starts when every selected Client is READY; no manual ARM.")
            self.remote_job_review.set_text("\n".join(lines))
        except Exception as error:
            self.remote_job_review.set_text(self.tr("remote_job_form_required") + str(error))

    def _remote_job_form_changed(self, *_args: Any) -> None:
        if not hasattr(self, "remote_job_form"):
            return
        operation = self._remote_job_form_value("operation")
        transport = self._remote_job_form_value("transport")
        policy = self._remote_job_form_value("start_policy")
        boot_method = self._remote_job_form_value("boot_method")
        admission_mode = self._remote_job_form_value("admission_mode")
        pxe = boot_method == "pxe"
        self.remote_job_form_rows["boot_method"].set_visible(operation == "restore")
        self.remote_job_form_rows["admission_mode"].set_visible(pxe)
        self.remote_job_form_rows["transport"].set_visible(operation == "restore")
        self.remote_job_form["transport"].set_sensitive(operation == "restore")
        self.remote_job_form_rows["network_interface"].set_visible(operation == "restore" and not pxe)
        self.remote_job_form_rows["authorized_clients"].set_visible(not pxe)
        self.remote_job_form_rows["start_policy"].set_visible(not pxe)
        self.remote_job_form_rows["image_id"].set_visible(operation != "clone")
        self.remote_job_form_rows["source_device"].set_visible(operation == "clone")
        image_url = self._remote_job_form_value("image_url") if operation == "restore" else ""
        self.remote_job_form_rows["image_url"].set_visible(operation == "restore")
        self.remote_job_form_rows["repository_id"].set_visible(operation != "clone" and not bool(image_url))
        self.remote_job_form_rows["expected_clients"].set_visible(policy == "expected_clients")
        self.remote_job_form_rows["target_bindings"].set_visible(
            operation == "restore" and not pxe and (policy == "automatic" or self._remote_job_form_value("target_type") == "partition")
        )
        self.remote_job_form_rows["expected_clients"].set_visible(not pxe and policy == "expected_clients")
        try:
            payload = self._remote_job_form_payload()
            self.remote_job_json.get_buffer().set_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            summary = (
                f"{payload['target_type']} · "
                f"{'dynamic PXE' if payload['boot_method'] == 'pxe' else str(len(payload['authorized_clients'])) + ' Clients'} · "
                f"{payload['transport']} · {payload['start_policy']}"
            )
            if payload["boot_method"] == "pxe":
                summary += f" · {payload['admission_mode']} admission"
            elif policy == "automatic":
                summary += " · starts when every selected Client is READY"
            self.remote_job_result.set_text(self.tr("remote_job_form_valid") + " " + summary)
        except Exception as error:
            self.remote_job_result.set_text(self.tr("remote_job_form_required") + str(error))
        if getattr(self, "_remote_job_wizard_step", 0) == 2:
            self._refresh_remote_job_review()

    def _create_remote_job_from_form(self, _button: Gtk.Button) -> None:
        try:
            job = self._remote_job_form_payload()
        except Exception as error:
            self.remote_job_result.set_text(self.tr("remote_job_form_invalid") + str(error))
            return
        page_generation = self._remote_jobs_page_generation
        self.remote_job_json.get_buffer().set_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n")
        self.remote_job_result.set_text(self.tr("remote_job_validating_saving"))
        self.api.submit(
            "create_deployment_job", {"job": job},
            on_success=lambda result, generation=page_generation: self._remote_job_action_done(
                result, generation, action="create_deployment_job_visual"
            ),
            on_error=lambda error, generation=page_generation: self._remote_job_action_failed(error, generation),
        )

    def _remote_job_json_text(self) -> str:
        buffer = self.remote_job_json.get_buffer()
        start, end = buffer.get_bounds()
        return buffer.get_text(start, end, True)

    def _create_remote_job(self, _button: Gtk.Button) -> None:
        try:
            job = json.loads(self._remote_job_json_text())
            if not isinstance(job, dict):
                raise ValueError(self.tr("remote_job_definition_object_required"))
        except (json.JSONDecodeError, ValueError) as error:
            self.remote_job_result.set_text(self.tr('remote_job_invalid_json') + str(error))
            return
        page_generation = self._remote_jobs_page_generation
        self.remote_job_result.set_text(self.tr('remote_job_validating_saving'))
        self.api.submit(
            "create_deployment_job", {"job": job},
            on_success=lambda result, generation=page_generation: self._remote_job_action_done(
                result, generation, action="create_deployment_job"
            ),
            on_error=lambda error, generation=page_generation: self._remote_job_action_failed(error, generation),
        )

    def _import_remote_job(self, _button: Gtk.Button) -> None:
        import base64
        source_index = self.remote_import_source.get_selected()
        source = ("upload", "url", "repository", "scp")[source_index] if source_index < 4 else ""
        value = self.remote_import_path.get_text().strip()
        params: dict[str, Any] = {"source": source}
        if source == "upload":
            try:
                if not value:
                    raise ValueError(self.tr("pxe_answer_local_path_required"))
                payload = Path(value).expanduser().read_bytes()
                if not 1 <= len(payload) <= 64 * 1024:
                    raise ValueError(self.tr("pxe_answer_size_invalid"))
                params["answer_base64"] = base64.b64encode(payload).decode("ascii")
            except (OSError, ValueError) as error:
                self.remote_job_result.set_text(self.tr('remote_job_file_read_error') + str(error))
                return
        elif source == "url":
            if not value:
                self.remote_job_result.set_text(self.tr('remote_job_url_required'))
                return
            params["url"] = value
        elif source in {"repository", "scp"}:
            selected = self.remote_import_repository.get_selected()
            rows = getattr(self, "_remote_import_rows", [])
            if selected == 0 or selected - 1 >= len(rows) or not value:
                self.remote_job_result.set_text(self.tr('remote_job_repository_path_required'))
                return
            repository = rows[selected - 1]
            if source == "scp" and repository.get("provider") != "sshfs":
                self.remote_job_result.set_text(self.tr("remote_job_scp_sshfs_required"))
                return
            params["repository_id"] = repository.get("id")
            params["source_path"] = value
        else:
            self.remote_job_result.set_text(self.tr("remote_job_select_valid_source"))
            return
        page_generation = self._remote_jobs_page_generation
        self.remote_job_result.set_text(self.tr('remote_job_downloading_validating'))
        self.api.submit(
            "import_deployment_job", params,
            on_success=lambda result, generation=page_generation: self._remote_job_imported(result, generation),
            on_error=lambda error, generation=page_generation: self._remote_job_action_failed(error, generation),
        )

    def _remote_job_imported(
        self, result: dict[str, Any], page_generation: int | None = None
    ) -> None:
        self._remote_job_import_result = result
        if page_generation is not None and page_generation != self._remote_jobs_page_generation:
            return
        job = result.get("job")
        if not isinstance(job, dict):
            self.remote_job_result.set_text(self.tr('remote_job_backend_invalid_definition'))
            return
        self.remote_job_json.get_buffer().set_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n")
        self.remote_job_result.set_text(str(result.get("message") or self.tr('remote_job_imported_review_save')))

    @staticmethod
    def _gtk_deployment_arm_phrase(job: dict[str, Any]) -> str:
        job_id = str(job.get("job_id") or "")
        if job.get("operation") == "clone":
            return f"ARM {job_id} AND READ {job.get('source_device')}"
        return f"ARM {job_id}"

    def _run_remote_job_action(self, _button: Gtk.Button) -> None:
        selected = self.remote_job_select.get_selected()
        jobs = getattr(self, "_remote_jobs", [])
        if selected == 0 or selected - 1 >= len(jobs):
            self.remote_job_result.set_text(self.tr('remote_job_select_persisted'))
            return
        job = jobs[selected - 1]
        job_id = str(job.get("job_id") or "")
        confirmation = self.remote_job_confirmation.get_text()
        actions = ("status", "start", "refresh", "arm", "cancel", "stop", "reconcile")
        action_index = self.remote_job_action.get_selected()
        if not job_id or action_index >= len(actions):
            self.remote_job_result.set_text(self.tr('remote_job_invalid_job_action'))
            return
        action = actions[action_index]
        if action == "start":
            if job.get("interrupted") or job.get("job_state") != "created":
                self.remote_job_result.set_text(self.tr('remote_job_start_only_new'))
                return
            self._submit_remote_job_action("start_deployment_service", {"job_id": job_id})
        elif action in {"status", "refresh"}:
            self._submit_remote_job_action("deployment_service_status", {"job_id": job_id})
        elif action == "arm":
            expected = self._gtk_deployment_arm_phrase(job)
            if job.get("job_state") != "created" or confirmation != expected:
                self.remote_job_result.set_text(self.tr("remote_job_armed_confirmation").format(expected=expected))
                return
            params = {"job_id": job_id, "confirmation": confirmation}
            if job.get("operation") in {"save", "restore"}:
                passphrase = self.remote_job_passphrase.get_text()
                if passphrase:
                    params["passphrase"] = passphrase
                self.remote_job_passphrase.set_text("")
            self._submit_remote_job_action("arm_deployment_job", params)
        elif action == "cancel":
            expected = f"CANCEL {job_id}"
            if confirmation != expected:
                self.remote_job_result.set_text(self.tr("remote_job_confirmation").format(expected=expected))
                return
            self._submit_remote_job_action("cancel_deployment_job", {"job_id": job_id, "confirmation": confirmation})
        elif action == "reconcile":
            expected = f"RECONCILE {job_id}"
            if not job.get("interrupted") or confirmation != expected:
                self.remote_job_result.set_text(self.tr("remote_job_interrupted_confirmation").format(expected=expected))
                return
            self._submit_remote_job_action("reconcile_deployment_job", {"job_id": job_id, "confirmation": confirmation})
        elif action == "stop":
            page_generation = self._remote_jobs_page_generation
            self.remote_job_result.set_text(self.tr('remote_job_checking_idle_before_stop'))
            self.api.submit(
                "deployment_service_status", {"job_id": job_id},
                on_success=lambda result, generation=page_generation: self._stop_remote_job_after_status(
                    job_id, result, generation
                ),
                on_error=lambda error, generation=page_generation: self._remote_job_action_failed(error, generation, job_id),
            )

    def _remote_job_context_is_current(
        self, page_generation: int | None, job_id: str | None
    ) -> bool:
        if page_generation is not None and page_generation != self._remote_jobs_page_generation:
            return False
        if job_id is None:
            return True
        selected = self.remote_job_select.get_selected()
        jobs = getattr(self, "_remote_jobs", [])
        return selected > 0 and selected - 1 < len(jobs) and str(jobs[selected - 1].get("job_id") or "") == job_id

    def _stop_remote_job_after_status(
        self, job_id: str, status: dict[str, Any], page_generation: int | None = None
    ) -> None:
        if not self._remote_job_context_is_current(page_generation, job_id):
            return
        clients = status.get("clients") or []
        running_clients = any(isinstance(item, dict) and item.get("state") == "running" for item in clients)
        if status.get("worker_active") or status.get("job_state") == "running" or running_clients:
            self.remote_job_result.set_text(self.tr('remote_job_stop_active_blocked'))
            return
        self._submit_remote_job_action("stop_deployment_service", {"job_id": job_id}, page_generation)

    def _submit_remote_job_action(
        self, action: str, params: dict[str, Any], page_generation: int | None = None
    ) -> None:
        generation = self._remote_jobs_page_generation if page_generation is None else page_generation
        job_id = str(params.get("job_id") or "") or None
        action_key = {
            "start_deployment_service": "remote_job_action_start_service",
            "deployment_service_status": "remote_job_action_status",
            "arm_deployment_job": "remote_job_action_arm",
            "cancel_deployment_job": "remote_job_action_cancel",
            "reconcile_deployment_job": "remote_job_action_reconcile",
            "stop_deployment_service": "remote_job_action_stop",
        }.get(action, "remote_job_action_status")
        self.remote_job_result.set_text(self.tr("remote_job_action_running").format(action=self.tr(action_key)))
        self.api.submit(
            action, params,
            on_success=lambda result: self._remote_job_action_done(result, generation, job_id, action),
            on_error=lambda error: self._remote_job_action_failed(error, generation, job_id),
        )

    def _remote_job_action_done(
        self, result: dict[str, Any], page_generation: int | None = None,
        job_id: str | None = None, action: str | None = None,
    ) -> None:
        results = getattr(self, "_remote_job_action_results", [])
        results.append({"action": action, "job_id": job_id, "result": result})
        self._remote_job_action_results = results
        if not self._remote_job_context_is_current(page_generation, job_id):
            return
        if action == "create_deployment_job_visual":
            self._remote_job_form_id = None
            self._remote_job_form_changed()
        self.remote_job_confirmation.set_text("")
        if hasattr(self, "remote_job_passphrase"):
            self.remote_job_passphrase.set_text("")
        self.remote_job_result.set_text(json.dumps(result, ensure_ascii=False, indent=2))
        generation = page_generation
        self.api.submit(
            "deployment_jobs",
            on_success=lambda response: self._populate_remote_job_controls(response)
            if self._remote_job_context_is_current(generation, job_id) else None,
            on_error=lambda error: self._remote_job_action_failed(error, generation, job_id),
        )

    def _remote_job_action_failed(
        self, error: Exception, page_generation: int | None = None,
        job_id: str | None = None,
    ) -> None:
        if not self._remote_job_context_is_current(page_generation, job_id):
            return
        self.remote_job_result.set_text(self.tr('remote_job_action_failed') + str(error))

    def _show_images_page(self) -> None:
        self._image_page_generation = getattr(self, "_image_page_generation", 0) + 1
        page_generation = self._image_page_generation
        window_generation = self._page_generation
        self._image_window_page_generation = window_generation
        self._image_catalog_generation = getattr(self, "_image_catalog_generation", 0) + 1
        self._image_browse_generation = getattr(self, "_image_browse_generation", 0) + 1
        self.image_catalog = []
        self.image_layout = None
        self.image_session_id = ""
        self.page_description.set_text(self.tr("image_page_description"))
        self._append_local_network_setup(visible=False)

        def add_image_row(group: Adw.PreferencesGroup, title: str, widget: Gtk.Widget, subtitle: str = "") -> Adw.ActionRow:
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            row.add_suffix(widget)
            row.set_activatable_widget(widget)
            group.add(row)
            return row

        catalog_group = Adw.PreferencesGroup(
            title=self.tr("image_catalog_group"),
            description=self.tr("image_catalog_group_desc"),
        )
        self.page_body.append(catalog_group)
        self.image_repository = Gtk.DropDown.new_from_strings([self.tr("image_loading_repositories")])
        add_image_row(catalog_group, self.tr("image_repository"), self.image_repository)
        webdav_group = Adw.PreferencesGroup(
            title=self.tr("image_repository") + " · WebDAV",
            description=self.tr("image_repository") + " · WebDAV / WebDAVS",
        )
        self.page_body.append(webdav_group)
        self.webdav_repository_id = Gtk.Entry()
        self.webdav_repository_id.set_placeholder_text(self.tr("repo_identifier"))
        add_image_row(webdav_group, self.tr("repo_identifier"), self.webdav_repository_id)
        self.webdav_provider = Gtk.DropDown.new_from_strings(["WebDAV (HTTP)", "WebDAVS (HTTPS)"])
        add_image_row(webdav_group, self.tr("repo_remote_types"), self.webdav_provider)
        self.webdav_host = Gtk.Entry()
        self.webdav_host.set_placeholder_text("dav.example.net")
        add_image_row(webdav_group, self.tr("repo_server_address"), self.webdav_host)
        self.webdav_path = Gtk.Entry()
        self.webdav_path.set_placeholder_text("/images")
        add_image_row(webdav_group, self.tr("image_path_inside_fs"), self.webdav_path)
        self.webdav_username = Gtk.Entry()
        self.webdav_username.set_placeholder_text("username")
        add_image_row(webdav_group, self.tr("repo_user"), self.webdav_username)
        self.webdav_credential_id = Gtk.Entry()
        self.webdav_credential_id.set_placeholder_text("credential-id")
        add_image_row(webdav_group, self.tr("repo_credential_id"), self.webdav_credential_id)
        self.webdav_credential_source = Gtk.Entry()
        self.webdav_credential_source.set_placeholder_text(self.tr("image_file_path_hint"))
        add_image_row(webdav_group, self.tr("credential_source_path_hint"), self.webdav_credential_source)
        self.webdav_credential_file = Gtk.Entry()
        self.webdav_credential_file.set_placeholder_text("/etc/credstore.encrypted/feclora/...")
        add_image_row(webdav_group, self.tr("repo_installed_credential"), self.webdav_credential_file)
        self.webdav_read_only = Gtk.CheckButton(label=self.tr("image_read_only_suffix"))
        webdav_group.add(self.webdav_read_only)
        webdav_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for label, callback in (
            (self.tr("repo_import_credential"), self._store_webdav_credential),
            (self.tr("repo_save_sshfs"), self._save_webdav_repository),
            (self.tr("repo_save_sshfs"), self._update_webdav_repository),
            (self.tr("repo_remove"), lambda _button: self._webdav_repository_action("remove_remote_repository")),
            (self.tr("local_repo_mount"), lambda _button: self._webdav_repository_action("mount_remote_repository")),
            (self.tr("local_repo_unmount"), lambda _button: self._webdav_repository_action("unmount_remote_repository")),
            (self.tr("image_verify_integrity"), lambda _button: self._webdav_repository_action("check_remote_repository")),
        ):
            button = Gtk.Button(label=label)
            button.connect("clicked", callback)
            webdav_actions.append(button)
        webdav_group.add(webdav_actions)
        self.webdav_status = Gtk.Label(label="", xalign=0)
        self.webdav_status.set_wrap(True)
        webdav_group.add(self.webdav_status)
        self.image_local_device = Gtk.DropDown.new_from_strings([self.tr("image_loading_repositories")])
        add_image_row(catalog_group, self.tr("local_repo_mount_device"), self.image_local_device)
        local_mount_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mount_local = Gtk.Button(label=self.tr("local_repo_mount"))
        unmount_local = Gtk.Button(label=self.tr("local_repo_unmount"))
        local_mount_actions.append(mount_local)
        local_mount_actions.append(unmount_local)
        catalog_group.add(local_mount_actions)
        mount_local.connect("clicked", self._mount_selected_local_repository)
        unmount_local.connect("clicked", self._unmount_selected_local_repository)
        self.api.submit(
            "inventory",
            on_success=lambda result: self._populate_image_mountable_devices(result)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
        )
        self.image_select = Gtk.DropDown.new_from_strings([self.tr("image_loading_images")])
        add_image_row(catalog_group, self.tr("image_disk_image"), self.image_select)
        self.image_catalog_stack = Gtk.Stack()
        self.image_catalog_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.image_catalog_stack.add_named(self.image_select, "images")
        self.image_catalog_empty = Adw.StatusPage(
            title=self.tr("image_no_disk_images"),
            description=self.tr("image_no_disk_images_desc"),
            icon_name="drive-harddisk-symbolic",
        )
        self.image_catalog_stack.add_named(self.image_catalog_empty, "empty")
        self.image_catalog_loading = Adw.StatusPage(
            title=self.tr("image_loading_catalog"),
            description=self.tr("image_loading_catalog_desc"),
            icon_name="content-loading-symbolic",
        )
        self.image_catalog_stack.add_named(self.image_catalog_loading, "loading")
        self.image_catalog_error = Adw.StatusPage(
            title=self.tr("image_catalog_load_error"),
            description=self.tr("image_catalog_load_error_desc"),
            icon_name="dialog-error-symbolic",
        )
        self.image_catalog_stack.add_named(self.image_catalog_error, "error")
        self.image_catalog_stack.set_visible_child_name("loading")
        catalog_group.add(self.image_catalog_stack)

        inspect_group = Adw.PreferencesGroup(
            title=self.tr("image_inspection_group"),
            description=self.tr("image_inspection_group_desc"),
        )
        self.page_body.append(inspect_group)
        inspect = Gtk.Button(label=self.tr("image_inspect_partition_table"))
        add_image_row(inspect_group, self.tr("image_inspect_structure"), inspect)
        inspect.connect("clicked", self._inspect_selected_image)
        self.image_partition = Gtk.DropDown.new_from_strings([self.tr("image_select_partition_first")])
        add_image_row(inspect_group, self.tr("image_partition"), self.image_partition)
        self.image_passphrase = Gtk.PasswordEntry()
        self.image_passphrase.set_show_peek_icon(True)
        self.image_passphrase.set_placeholder_text(self.tr("one_time_age_passphrase"))
        add_image_row(inspect_group, self.tr("cap_passphrase"), self.image_passphrase)
        verify = Gtk.Button(label=self.tr("image_verify_integrity"))
        add_image_row(inspect_group, self.tr("image_integrity"), verify)
        verify.connect("clicked", self._verify_selected_image)

        browse_group = Adw.PreferencesGroup(
            title=self.tr("image_browse_group"),
            description=self.tr("image_browse_desc"),
        )
        self.page_body.append(browse_group)
        self.image_browse_path = Gtk.Entry()
        self.image_browse_path.set_text("/")
        add_image_row(browse_group, self.tr("image_path_inside_fs"), self.image_browse_path)
        browse = Gtk.Button(label=self.tr("image_browse_directory"))
        add_image_row(browse_group, self.tr("image_browsing"), browse)
        browse.connect("clicked", self._browse_selected_image)
        self.image_download_path = Gtk.Entry()
        self.image_download_path.set_placeholder_text(self.tr("image_file_path_hint"))
        add_image_row(browse_group, self.tr("image_source_file_absolute"), self.image_download_path)
        download = Gtk.Button(label=self.tr("image_download"))
        add_image_row(browse_group, self.tr("image_safe_download"), download)
        download.connect("clicked", self._download_selected_image_file)

        extraction_group = Adw.PreferencesGroup(
            title=self.tr("image_extraction_group"),
            description=self.tr("image_extraction_desc"),
        )
        self.page_body.append(extraction_group)
        self.image_extract_url = Gtk.Entry()
        self.image_extract_url.set_placeholder_text(self.tr("http_https_url"))
        add_image_row(extraction_group, self.tr("http_https_url"), self.image_extract_url)
        self.image_extract_image_id = Gtk.Entry()
        self.image_extract_image_id.set_placeholder_text(self.tr("image_disk_image"))
        add_image_row(extraction_group, self.tr("image_disk_image"), self.image_extract_image_id)
        self.image_extract_selector = Gtk.Entry()
        self.image_extract_selector.set_placeholder_text(self.tr("image_partition"))
        add_image_row(extraction_group, self.tr("image_partition"), self.image_extract_selector)
        extract = Gtk.Button(label=self.tr("image_extract_partition"))
        add_image_row(extraction_group, self.tr("image_start_extraction"), extract)
        extract.connect("clicked", self._extract_selected_partition)
        self.image_cancel = Gtk.Button(label=self.tr("image_cancel_extraction"))
        self.image_cancel.set_sensitive(False)
        add_image_row(extraction_group, self.tr("image_cancel"), self.image_cancel)
        self.image_cancel.connect("clicked", self._cancel_image_extraction)

        result_group = Adw.PreferencesGroup(
            title=self.tr("image_result_activity"),
            description=self.tr("image_result_activity_desc"),
        )
        self.page_body.append(result_group)
        self.image_result = Gtk.Label(label="", xalign=0)
        self.image_result.set_wrap(True)
        self.image_result.set_selectable(True)
        result_row = Adw.ActionRow(title=self.tr("image_operation_status"))
        result_row.add_suffix(self.image_result)
        result_group.add(result_row)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        self.image_entry_list = Gtk.ListBox()
        self.image_entry_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.image_entry_list.set_activate_on_single_click(False)
        self.image_entry_list.connect("row-activated", self._image_entry_activated)
        scroller.set_child(self.image_entry_list)
        result_group.add(scroller)
        self.image_listing = Gtk.Label(label="", xalign=0, yalign=0)
        self.image_listing.set_selectable(True)
        self.image_listing.set_wrap(True)
        result_group.add(self.image_listing)

        self.image_wizard_status = Gtk.Label(label="", xalign=0)
        self.image_wizard_status.set_wrap(True)
        self.page_body.append(self.image_wizard_status)
        image_wizard_navigation = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.page_body.append(image_wizard_navigation)
        self.image_wizard_back = Gtk.Button(label=self.tr("remote_job_wizard_back"))
        self.image_wizard_back.connect(
            "clicked", lambda _button: self._set_image_wizard_step(self.image_wizard.step - 1)
        )
        image_wizard_navigation.append(self.image_wizard_back)
        self.image_wizard_next = Gtk.Button(label=self.tr("remote_job_wizard_next"))
        self.image_wizard_next.add_css_class("suggested-action")
        self.image_wizard_next.connect("clicked", self._advance_image_wizard)
        image_wizard_navigation.append(self.image_wizard_next)
        self.image_wizard = ProgressiveWizard(
            {
                "catalog": catalog_group,
                "inspect": inspect_group,
                "browse": browse_group,
                "extract": extraction_group,
                "result": result_group,
            },
            self.image_wizard_status, self.image_wizard_back,
            self.image_wizard_next, self.tr,
        )
        self._set_image_wizard_step(0)

        self.image_select.connect("notify::selected", self._image_selection_changed)
        self.image_partition.connect("notify::selected", self._image_partition_changed)
        self._image_local_repositories = None
        self._image_remote_repositories = None
        self._image_s3_repositories = None
        self.api.submit(
            "local_repositories",
            on_success=lambda result: self._populate_image_local_repositories(result)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
        )
        self.api.submit(
            "remote_repositories",
            on_success=lambda result: self._populate_image_repositories(result)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
        )
        self.api.submit(
            "s3_repositories",
            on_success=lambda result: self._populate_image_s3_repositories(result)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
            if page_generation == self._image_page_generation and window_generation == self._page_generation else None,
        )
        pending_operation_id = getattr(self, "_latest_image_operation_id", None)
        if pending_operation_id:
            self.image_operation_id = pending_operation_id
            self.image_cancel.set_sensitive(True)
            self.image_result.set_text(self.tr("image_recover_tracking_prefix") + pending_operation_id + "…")
            self._poll_image_extraction(pending_operation_id, page_generation, window_generation)

    def _set_image_wizard_step(self, step: int) -> None:
        self.image_wizard.configure(
            (("catalog",), ("inspect",), ("browse", "result"), ("extract", "result")),
            step=step,
        )

    def _validate_image_wizard_step(self) -> str | None:
        if self.image_wizard.step == 0:
            return None if self._selected_image() else self.tr("image_select_image")
        if self.image_wizard.step == 1:
            try:
                self._selected_image_partition()
            except ValueError as error:
                return str(error)
        elif self.image_wizard.step == 2:
            if not self.image_session_id:
                return self.tr("image_browse_directory")
            if not self.image_download_path.get_text().strip():
                return self.tr("image_file_path_hint")
        return None

    def _advance_image_wizard(self, _button: Gtk.Button) -> None:
        self.image_wizard.advance(self._validate_image_wizard_step)

    def _populate_image_mountable_devices(self, inventory: dict[str, Any]) -> None:
        self.image_mountable_devices = [
            item for item in self._flatten_devices(inventory.get("devices"))
            if item.get("type") == "part" and item.get("path") and item.get("uuid")
            and item.get("filesystem") in {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs"}
            and not item.get("mountpoints")
        ]
        labels = [
            f'{item.get("path")} · {item.get("filesystem")} · {item.get("size", "")}'
            for item in self.image_mountable_devices
        ]
        self.image_local_device.set_model(Gtk.StringList.new(labels or [self.tr("local_repo_no_devices")]))
        self.image_local_device.set_selected(0)

    def _mount_selected_local_repository(self, _button: Gtk.Button) -> None:
        devices = getattr(self, "image_mountable_devices", [])
        index = self.image_local_device.get_selected()
        if index >= len(devices):
            self.image_result.set_text(self.tr("local_repo_select_device"))
            return
        device = devices[index].get("path")
        self.image_result.set_text(self.tr("querying"))
        self.api.submit(
            "mount_local_repository", {"device": device},
            on_success=lambda _result: self._refresh_image_local_repositories(),
            on_error=lambda error: self.image_result.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _unmount_selected_local_repository(self, _button: Gtk.Button) -> None:
        index = self.image_repository.get_selected()
        repositories = getattr(self, "image_repositories", [])
        if index <= 0 or index > len(repositories):
            self.image_result.set_text(self.tr("local_repo_select_repository"))
            return
        repository = repositories[index - 1]
        if repository.get("_repository_kind") != "local-partition":
            self.image_result.set_text(self.tr("local_repo_managed_only"))
            return
        self.api.submit(
            "unmount_local_repository", {"repository_id": repository.get("id")},
            on_success=lambda _result: self._refresh_image_local_repositories(),
            on_error=lambda error: self.image_result.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _refresh_image_local_repositories(self) -> None:
        self.api.submit(
            "local_repositories",
            on_success=self._populate_image_local_repositories,
            on_error=lambda error: self.image_result.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )
        self.api.submit(
            "inventory", on_success=self._populate_image_mountable_devices,
            on_error=lambda error: self.image_result.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _populate_image_local_repositories(self, result: dict[str, Any]) -> None:
        self._image_local_repositories = [
            {**item, "_repository_kind": "local-partition"}
            for item in result.get("repositories", [])
            if isinstance(item, dict) and item.get("id") and item.get("verified")
        ]
        self._finish_image_repository_loading()

    def _store_webdav_credential(self, _button: Gtk.Button) -> None:
        identifier = self.webdav_credential_id.get_text().strip()
        source_file = self.webdav_credential_source.get_text().strip()
        if not identifier or not source_file:
            self.webdav_status.set_text(self.tr("image_file_path_hint"))
            return
        self.api.submit(
            "put_systemd_credential",
            {"id": identifier, "kind": "webdav", "source_file": source_file, "replace": False},
            on_success=lambda result: (
                self.webdav_credential_file.set_text(result.get("credential", {}).get("path", "")),
                self.webdav_status.set_text(self.tr("image_verification_result_prefix") + json.dumps(result, ensure_ascii=False)),
            ),
            on_error=lambda error: self.webdav_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _save_webdav_repository(self, _button: Gtk.Button) -> None:
        identifier = self.webdav_repository_id.get_text().strip()
        provider_index = self.webdav_provider.get_selected()
        provider = ("webdav", "webdavs")[provider_index] if provider_index < 2 else "webdavs"
        credential_file = self.webdav_credential_file.get_text().strip()
        params = {
            "id": identifier, "provider": provider,
            "host": self.webdav_host.get_text().strip(),
            "remote_path": self.webdav_path.get_text().strip(),
            "username": self.webdav_username.get_text().strip(),
            "credential_file": credential_file or None,
            "identity_file": None, "known_hosts_file": None, "port": None,
            "read_only": self.webdav_read_only.get_active(),
        }
        if not identifier or not params["host"] or not params["remote_path"] or not params["username"] or not credential_file:
            self.webdav_status.set_text(self.tr("remote_job_form_required"))
            return
        self.api.submit(
            "add_remote_repository", params,
            on_success=lambda result: self._webdav_repository_saved(result),
            on_error=lambda error: self.webdav_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _update_webdav_repository(self, _button: Gtk.Button) -> None:
        identifier = self.webdav_repository_id.get_text().strip()
        provider_index = self.webdav_provider.get_selected()
        provider = ("webdav", "webdavs")[provider_index] if provider_index < 2 else "webdavs"
        credential_file = self.webdav_credential_file.get_text().strip()
        params = {
            "id": identifier, "provider": provider,
            "host": self.webdav_host.get_text().strip(),
            "remote_path": self.webdav_path.get_text().strip(),
            "username": self.webdav_username.get_text().strip(),
            "credential_file": credential_file or None,
            "identity_file": None, "known_hosts_file": None, "port": None,
            "read_only": self.webdav_read_only.get_active(),
        }
        if not identifier or not params["host"] or not params["remote_path"] or not params["username"] or not credential_file:
            self.webdav_status.set_text(self.tr("remote_job_form_required"))
            return
        self.api.submit(
            "update_remote_repository", params,
            on_success=self._webdav_repository_saved,
            on_error=lambda error: self.webdav_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _webdav_repository_saved(self, result: dict[str, Any]) -> None:
        self.webdav_status.set_text(self.tr("image_verification_result_prefix") + json.dumps(result, ensure_ascii=False))
        self.api.submit(
            "remote_repositories",
            on_success=self._populate_image_repositories,
            on_error=lambda error: self.webdav_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _webdav_repository_action(self, action: str) -> None:
        identifier = self.webdav_repository_id.get_text().strip()
        if not identifier:
            self.webdav_status.set_text(self.tr("repo_identifier"))
            return
        self.api.submit(
            action, {"id": identifier},
            on_success=lambda result: self._webdav_repository_saved(result),
            on_error=lambda error: self.webdav_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _populate_image_repositories(self, result: dict[str, Any]) -> None:
        self._image_remote_repositories = [
            {**item, "_repository_kind": "remote"}
            for item in result.get("repositories", [])
            if isinstance(item, dict) and item.get("id") and item.get("mounted") and item.get("verified")
        ]
        self._finish_image_repository_loading()

    def _populate_image_s3_repositories(self, result: dict[str, Any]) -> None:
        self._image_s3_repositories = [
            {**item, "_repository_kind": "s3"}
            for item in result.get("repositories", [])
            if isinstance(item, dict) and item.get("id")
        ]
        self._finish_image_repository_loading()

    def _finish_image_repository_loading(self) -> None:
        if self._image_local_repositories is None or self._image_remote_repositories is None or self._image_s3_repositories is None:
            return
        self.image_repositories = self._image_local_repositories + self._image_remote_repositories + self._image_s3_repositories
        labels = [
            str(item.get("id")) + (" · " + self.tr("image_s3_suffix") if item.get("_repository_kind") == "s3" else " · " + (str(item.get("filesystem")) + " · " + str(item.get("mountpoint")) if item.get("_repository_kind") == "local-partition" else str(item.get("provider"))))
            + (" · " + self.tr("image_read_only_suffix") if item.get("read_only") else "")
            for item in self.image_repositories
        ]
        self.image_repository.set_model(Gtk.StringList.new([self.tr("image_local_repository")] + labels))
        self.image_repository.set_selected(0)
        if not getattr(self, "_image_repository_signal_connected", False):
            self.image_repository.connect("notify::selected", self._image_repository_changed)
            self._image_repository_signal_connected = True
        self._load_image_catalog()

    def _image_repository_id(self) -> str | None:
        index = self.image_repository.get_selected()
        if index > 0 and index - 1 < len(getattr(self, "image_repositories", [])):
            return self.image_repositories[index - 1].get("id")
        return None

    def _image_repository_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        index = self.image_repository.get_selected()
        repositories = getattr(self, "image_repositories", [])
        selected_repository = repositories[index - 1] if 0 < index <= len(repositories) else {}
        self._set_local_network_setup_visible(selected_repository.get("_repository_kind") in {"remote", "s3"})
        self._load_image_catalog()

    def _load_image_catalog(self) -> None:
        self._image_catalog_generation = getattr(self, "_image_catalog_generation", 0) + 1
        generation = self._image_catalog_generation
        page_generation = self._image_page_generation
        window_generation = self._image_window_page_generation
        self.image_catalog = []
        self.image_select.set_model(Gtk.StringList.new([self.tr("image_loading_images")]))
        self.image_select.set_selected(0)
        self._reset_image_layout()
        self.image_catalog_stack.set_visible_child_name("loading")
        repository_id = self._image_repository_id()
        if repository_id:
            self.api.submit(
                "repository_images", {"repository_id": repository_id},
                on_success=lambda result: self._populate_image_catalog(result)
                if page_generation == self._image_page_generation and window_generation == self._page_generation and generation == self._image_catalog_generation else None,
                on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
                if page_generation == self._image_page_generation and window_generation == self._page_generation and generation == self._image_catalog_generation else None,
            )
        else:
            self.api.submit(
                "images",
                on_success=lambda result: self._populate_image_catalog(result)
                if page_generation == self._image_page_generation and window_generation == self._page_generation and generation == self._image_catalog_generation else None,
                on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
                if page_generation == self._image_page_generation and window_generation == self._page_generation and generation == self._image_catalog_generation else None,
            )

    def _populate_image_catalog(self, result: dict[str, Any]) -> None:
        self.image_catalog = [item for item in result.get("images", []) if isinstance(item, dict) and item.get("image_type") in {"disk", "partition"} and item.get("image_id")]
        labels = [str(item["image_id"]) + " · " + ("Disk" if item.get("image_type") == "disk" else "Partition") + " · " + str(item.get("source_size_bytes", 0)) + " bytes" for item in self.image_catalog]
        self.image_select.set_model(Gtk.StringList.new(labels or []))
        self.image_select.set_selected(0)
        self.image_catalog_stack.set_visible_child_name("images" if self.image_catalog else "empty")
        self._reset_image_layout()

    def _image_selection_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        self._reset_image_layout()

    def _reset_image_layout(self) -> None:
        self._image_browse_generation = getattr(self, "_image_browse_generation", 0) + 1
        self.image_layout = None
        self.image_session_id = ""
        self.image_partition.set_model(Gtk.StringList.new([self.tr("image_select_partition_first")]))
        self.image_partition.set_selected(0)
        self.image_listing.set_text("")
        while child := self.image_entry_list.get_first_child():
            self.image_entry_list.remove(child)
        self.image_result.set_text("")

    def _selected_image(self) -> dict[str, Any] | None:
        index = self.image_select.get_selected()
        return self.image_catalog[index] if index < len(getattr(self, "image_catalog", [])) else None

    def _submit_image_request(
        self, action: str, params: dict[str, Any], *, on_success: Any,
        on_error: Any, on_event: Any = None,
    ) -> None:
        passphrase = self.image_passphrase.get_text() if hasattr(self, "image_passphrase") else ""
        if not passphrase:
            self.api.submit(action, params, on_success=on_success, on_error=on_error, on_event=on_event)
            return
        operation_id = str(uuid.uuid4())
        self.image_passphrase.set_text("")
        self.api.submit(
            "provide_image_passphrase",
            {"operation_id": operation_id, "passphrase": passphrase},
            on_success=lambda _result: self.api.submit(
                action, {**params, "passphrase_operation_id": operation_id},
                on_success=on_success, on_error=on_error, on_event=on_event,
            ),
            on_error=on_error,
        )

    def _verify_selected_image(self, _button: Gtk.Button) -> None:
        image = self._selected_image()
        if not image:
            self.image_result.set_text(self.tr("image_select_image"))
            return
        params = {"image_id": image["image_id"]}
        repository_id = self._image_repository_id()
        if repository_id:
            params["repository_id"] = repository_id
        self.image_result.set_text(self.tr("image_verify_artifacts"))
        self._image_verification_generation = getattr(self, "_image_verification_generation", 0) + 1
        request_generation = self._image_verification_generation
        page_generation = self._image_page_generation
        window_generation = self._image_window_page_generation
        catalog_generation = self._image_catalog_generation
        image_id = image["image_id"]
        self._submit_image_request(
            "verify_image", params,
            on_success=lambda result: self._show_image_verification(result, image_id, repository_id, page_generation, window_generation, catalog_generation, request_generation),
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
            if self._image_view_is_current(page_generation, window_generation, catalog_generation) and request_generation == self._image_verification_generation else None,
        )

    def _show_image_verification(
        self, result: dict[str, Any], image_id: str | None = None,
        repository_id: str | None = None, page_generation: int | None = None,
        window_generation: int | None = None, catalog_generation: int | None = None,
        request_generation: int | None = None,
    ) -> None:
        self._image_verification_results = getattr(self, "_image_verification_results", {})
        self._image_verification_results[(repository_id, image_id)] = result
        if (
            not self._image_view_is_current(page_generation, window_generation, catalog_generation)
            or request_generation != self._image_verification_generation
            or (self._selected_image() or {}).get("image_id") != image_id
            or self._image_repository_id() != repository_id
        ):
            return
        import json
        self.image_result.set_text(self.tr("image_verification_result_prefix") + json.dumps(result, ensure_ascii=False))

    def _inspect_selected_image(self, _button: Gtk.Button) -> None:
        image = self._selected_image()
        if not image:
            self.image_result.set_text(self.tr("image_select_image"))
            return
        if image.get("image_type") == "partition":
            self._reset_image_layout()
            layout = {
                "image_id": image["image_id"],
                "source_size_bytes": image.get("source_size_bytes", 0),
                "logical_sector_size": image.get("logical_sector_size", "—"),
                "partitions": [{"selector": "filesystem", "node": "filesystem",
                                "size_bytes": image.get("source_size_bytes", 0)}],
                "message": "Standalone partition image; its filesystem is opened directly.",
            }
            self.image_layout = layout
            self.image_partition.set_model(Gtk.StringList.new([
                self.tr("image_select_partition"), "Filesystem · " + str(image.get("source_size_bytes", 0)) + " bytes"
            ]))
            self.image_partition.set_selected(1)
            self.image_result.set_text(self.tr("cap_standalone_partition_hint"))
            return
        params = {"image_id": image["image_id"]}
        repository_id = self._image_repository_id()
        if repository_id:
            params["repository_id"] = repository_id
        page_generation = self._image_page_generation
        window_generation = self._image_window_page_generation
        catalog_generation = self._image_catalog_generation
        self._image_inspection_generation = getattr(self, "_image_inspection_generation", 0) + 1
        request_generation = self._image_inspection_generation
        image_id = image["image_id"]
        # Never leave a previously verified partition table usable when re-inspection starts.
        self._reset_image_layout()
        self.image_result.set_text(self.tr("image_verify_manifest"))
        self.api.submit(
            "inspect_image_layout", params,
            on_success=lambda layout: self._show_image_layout(layout, image_id, repository_id, page_generation, window_generation, catalog_generation, request_generation),
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation)
            if self._image_view_is_current(page_generation, window_generation, catalog_generation) and request_generation == self._image_inspection_generation else None,
        )

    def _show_image_layout(
        self, layout: dict[str, Any], image_id: str | None = None,
        repository_id: str | None = None, page_generation: int | None = None,
        window_generation: int | None = None, catalog_generation: int | None = None,
        request_generation: int | None = None,
    ) -> None:
        self._image_inspection_results = getattr(self, "_image_inspection_results", {})
        self._image_inspection_results[(repository_id, image_id)] = layout
        image = self._selected_image()
        if (
            not self._image_view_is_current(page_generation, window_generation, catalog_generation)
            or request_generation != self._image_inspection_generation
            or not image or image.get("image_id") != image_id
            or self._image_repository_id() != repository_id
            or layout.get("image_id") != image_id
        ):
            return
        self.image_layout = layout
        partitions = layout.get("partitions") or []
        labels = [self.tr("image_select_partition")] + [
            f"{item.get('node')} · {item.get('uuid') or item.get('name') or item.get('selector')} · {item.get('size_bytes', 0)} bytes"
            for item in partitions if item.get("selector")
        ]
        self.image_partition.set_model(Gtk.StringList.new(labels))
        self.image_partition.set_selected(0)
        self.image_result.set_text(self.tr("image_layout_summary").format(message=layout.get("message") or self.tr("image_verified_table"), partitions=len(partitions), bytes=layout.get("source_size_bytes", 0), sector=layout.get("logical_sector_size", "—")))

    def _selected_image_partition(self) -> tuple[dict[str, Any], int, str]:
        image = self._selected_image()
        layout = getattr(self, "image_layout", None)
        index = self.image_partition.get_selected()
        if not image or not layout or layout.get("image_id") != image["image_id"]:
            raise ValueError(self.tr("image_inspect_selected_first"))
        if index == 0 or index > len(layout.get("partitions", [])):
            raise ValueError(self.tr("image_select_partition_verified"))
        part = layout["partitions"][index - 1]
        return image, index, part["selector"]

    def _image_browse_params(self, download: bool = False) -> dict[str, Any]:
        image, index, _selector = self._selected_image_partition()
        params = {"image_id": image["image_id"], "partition_index": 0 if image.get("image_type") == "partition" else index, "path": self.image_browse_path.get_text().strip() or "/"}
        repository_id = self._image_repository_id()
        if repository_id:
            params["repository_id"] = repository_id
        if getattr(self, "image_session_id", ""):
            params["session_id"] = self.image_session_id
        if download:
            params["download"] = True
        return params

    def _browse_selected_image(self, _button: Gtk.Button) -> None:
        try:
            params = self._image_browse_params()
        except ValueError as exc:
            self.image_result.set_text(str(exc))
            return
        self._image_browse_generation = getattr(self, "_image_browse_generation", 0) + 1
        browse_generation = self._image_browse_generation
        page_generation = self._image_page_generation
        window_generation = self._image_window_page_generation
        catalog_generation = self._image_catalog_generation
        self._submit_image_request(
            "browse_image", params,
            on_success=lambda result: self._show_image_directory(result)
            if browse_generation == self._image_browse_generation
            and page_generation == self._image_page_generation
            and window_generation == self._page_generation
            and catalog_generation == self._image_catalog_generation else None,
            on_error=lambda error: self._image_browse_failed(error, page_generation, window_generation, catalog_generation, browse_generation),
        )

    def _image_browse_failed(
        self, error: Exception, page_generation: int, window_generation: int,
        catalog_generation: int, browse_generation: int,
    ) -> None:
        self._image_browse_errors = getattr(self, "_image_browse_errors", [])
        self._image_browse_errors.append(str(error))
        if (
            not self._image_view_is_current(page_generation, window_generation, catalog_generation)
            or browse_generation != self._image_browse_generation
        ):
            return
        self.image_session_id = ""
        self.image_listing.set_text("")
        while child := self.image_entry_list.get_first_child():
            self.image_entry_list.remove(child)
        self.image_result.set_text(self.tr("image_browse_error_prefix") + str(error))

    def _image_entry_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        # Row metadata comes from the validated browse response, not user-entered
        # shell text. File paths are passed back through the existing safe API.
        value = row.get_name()
        if "|" not in value:
            return
        kind, path = value.split("|", 1)
        if not path.startswith("/") or "\\x00" in path:
            return
        if kind == "directory":
            self.image_browse_path.set_text(path)
            self._browse_selected_image(None)
        elif kind == "file":
            self.image_download_path.set_text(path)
            self.image_result.set_text(self.tr("image_file_selected"))

    def _show_image_directory(self, result: dict[str, Any]) -> None:
        from pathlib import PurePosixPath

        self.image_session_id = result.get("session_id", "")
        current_path = result.get("path", "/")
        self.image_browse_path.set_text(current_path)
        while child := self.image_entry_list.get_first_child():
            self.image_entry_list.remove(child)
        entries = result.get("entries") or []
        if current_path != "/":
            parent_path = str(PurePosixPath(current_path).parent)
            if not parent_path.startswith("/"):
                parent_path = "/"
            parent_row = Gtk.ListBoxRow()
            parent_row.set_name("directory|" + parent_path)
            parent_label = Gtk.Label(label="⬆", xalign=0)
            parent_label.set_margin_top(6)
            parent_label.set_margin_bottom(6)
            parent_label.set_margin_start(8)
            parent_label.set_margin_end(8)
            parent_row.set_child(parent_label)
            self.image_entry_list.append(parent_row)
        for item in entries:
            if not isinstance(item, dict):
                continue
            kind, name = item.get("kind"), item.get("name")
            if (
                kind not in {"directory", "file"}
                or not isinstance(name, str)
                or name in {"", ".", ".."}
                or "/" in name or "\\x00" in name
            ):
                continue
            path = str(PurePosixPath(current_path) / name)
            row = Gtk.ListBoxRow()
            row.set_name(kind + "|" + path)
            size = f" · {item.get('size_bytes')} bytes" if kind == "file" and isinstance(item.get("size_bytes"), int) else ""
            label = Gtk.Label(
                label=("📁 " if kind == "directory" else "📄 ") + name + size,
                xalign=0,
            )
            label.set_margin_top(6)
            label.set_margin_bottom(6)
            label.set_margin_start(8)
            label.set_margin_end(8)
            row.set_child(label)
            self.image_entry_list.append(row)
        self.image_listing.set_text(
            self.tr("image_empty_directory") if not entries
            else self.tr("image_entry_activation_hint")
        )
        self.image_result.set_text(self.tr("image_partition_summary").format(partition=result.get("partition", "—"), filesystem=result.get("filesystem", "—"), path=current_path))

    def _download_selected_image_file(self, _button: Gtk.Button) -> None:
        path = self.image_download_path.get_text().strip()
        if not path.startswith("/") or "\x00" in path:
            self.image_result.set_text(self.tr("image_absolute_path_required"))
            return
        try:
            params = self._image_browse_params(download=True)
            params["path"] = path
        except ValueError as exc:
            self.image_result.set_text(str(exc))
            return

        self._image_download_generation = getattr(self, "_image_download_generation", 0) + 1
        download_generation = self._image_download_generation
        page_generation = self._image_page_generation
        window_generation = self._image_window_page_generation
        catalog_generation = self._image_catalog_generation
        image_id = (self._selected_image() or {}).get("image_id")
        repository_id = self._image_repository_id()
        chooser = Gtk.FileChooserNative.new(
            self.tr("image_download"), self.application.get_active_window(),
            Gtk.FileChooserAction.SAVE, None, None,
        )
        chooser.set_current_name(Path(path).name or "image-file")
        chooser.set_do_overwrite_confirmation(True)

        def selected(dialog: Gtk.FileChooserNative, response: int) -> None:
            if response != Gtk.ResponseType.ACCEPT:
                dialog.destroy()
                return
            file = dialog.get_file()
            destination_text = file.get_path() if file is not None else None
            dialog.destroy()
            if not destination_text:
                self._image_download_failed(
                    OSError("the selected destination is not a local file"),
                    page_generation, window_generation, catalog_generation,
                    download_generation, image_id, repository_id,
                )
                return
            destination = Path(destination_text)
            try:
                if not destination.parent.is_dir():
                    raise OSError("the destination directory does not exist")
                descriptor, temporary_name = tempfile.mkstemp(
                    prefix=f".{destination.name}.", suffix=".part",
                    dir=destination.parent,
                )
                stream = os.fdopen(descriptor, "wb")
            except OSError as error:
                self._image_download_failed(
                    error, page_generation, window_generation, catalog_generation,
                    download_generation, image_id, repository_id,
                )
                return
            transfer = {
                "destination": destination, "temporary": Path(temporary_name),
                "stream": stream, "bytes_written": 0, "error": None,
            }
            pending = getattr(self, "_pending_image_downloads", {})
            pending[id(transfer)] = transfer
            self._pending_image_downloads = pending

            def receive(event: dict[str, Any]) -> None:
                if event.get("event") != "download_chunk" or transfer["error"] is not None:
                    return
                try:
                    chunk = base64.b64decode(event.get("data", ""), validate=True)
                    transfer["stream"].write(chunk)
                    transfer["bytes_written"] += len(chunk)
                except (OSError, ValueError, TypeError) as error:
                    transfer["error"] = error

            self._submit_image_request(
                "browse_image", params,
                on_event=receive,
                on_success=lambda result: self._save_image_download(
                    result, page_generation, window_generation, catalog_generation,
                    download_generation, image_id, repository_id, transfer,
                ),
                on_error=lambda error: self._image_download_failed(
                    error, page_generation, window_generation, catalog_generation,
                    download_generation, image_id, repository_id, transfer,
                ),
            )

        chooser.connect("response", selected)
        chooser.show()

    def _image_download_failed(
        self, error: Exception, page_generation: int, window_generation: int,
        catalog_generation: int, download_generation: int,
        image_id: str | None, repository_id: str | None,
        transfer: dict[str, Any] | None = None,
    ) -> None:
        if transfer is not None:
            try:
                transfer["stream"].close()
            except OSError:
                pass
            try:
                transfer["temporary"].unlink(missing_ok=True)
            except OSError as cleanup_error:
                error = OSError(f"{error}; cannot remove incomplete download: {cleanup_error}")
            else:
                getattr(self, "_pending_image_downloads", {}).pop(id(transfer), None)
        self._image_download_errors = getattr(self, "_image_download_errors", [])
        self._image_download_errors.append(str(error))
        if self._image_download_is_current(page_generation, window_generation, catalog_generation, download_generation, image_id, repository_id):
            self.image_result.set_text(self.tr("image_download_error_prefix") + str(error))

    def _save_image_download(
        self, result: dict[str, Any], page_generation: int | None = None,
        window_generation: int | None = None, catalog_generation: int | None = None,
        download_generation: int | None = None, image_id: str | None = None,
        repository_id: str | None = None, transfer: dict[str, Any] | None = None,
    ) -> None:
        try:
            if transfer is None or transfer["error"] is not None:
                raise OSError(str(transfer["error"]) if transfer else self.tr("image_download_data_invalid"))
            size = result.get("size_bytes")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise ValueError(self.tr("image_download_data_invalid"))
            if transfer["bytes_written"] != size:
                raise ValueError("downloaded file size does not match the verified source size")
            transfer["stream"].flush()
            os.fsync(transfer["stream"].fileno())
            transfer["stream"].close()
            destination = transfer["destination"]
            os.replace(transfer["temporary"], destination)
            try:
                directory_fd = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                # The file is already atomically published; some filesystems
                # do not support syncing directory descriptors.
                pass
        except (OSError, ValueError) as exc:
            self._image_download_failed(
                exc, page_generation, window_generation, catalog_generation,
                download_generation, image_id, repository_id, transfer,
            )
            return
        if transfer is not None:
            getattr(self, "_pending_image_downloads", {}).pop(id(transfer), None)
        self._image_download_results = getattr(self, "_image_download_results", [])
        self._image_download_results.append(str(destination))
        if self._image_download_is_current(page_generation, window_generation, catalog_generation, download_generation, image_id, repository_id):
            self.image_result.set_text(self.tr("image_file_saved_prefix") + str(destination))

    def _cleanup_pending_image_downloads(self) -> None:
        pending = getattr(self, "_pending_image_downloads", {})
        for key, transfer in tuple(pending.items()):
            try:
                transfer["stream"].close()
            except OSError:
                pass
            try:
                transfer["temporary"].unlink(missing_ok=True)
            except OSError:
                continue
            pending.pop(key, None)

    def _image_download_is_current(
        self, page_generation: int, window_generation: int, catalog_generation: int,
        download_generation: int, image_id: str | None, repository_id: str | None,
    ) -> bool:
        return (
            self._image_view_is_current(page_generation, window_generation, catalog_generation)
            and download_generation == self._image_download_generation
            and (self._selected_image() or {}).get("image_id") == image_id
            and self._image_repository_id() == repository_id
        )

    def _image_view_is_current(self, page_generation: int | None, window_generation: int | None, catalog_generation: int | None = None) -> bool:
        return (
            page_generation == self._image_page_generation
            and window_generation == self._page_generation
            and (catalog_generation is None or catalog_generation == self._image_catalog_generation)
        )

    def _image_partition_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        self._image_browse_generation = getattr(self, "_image_browse_generation", 0) + 1
        self.image_session_id = ""
        self.image_listing.set_text("")
        while child := self.image_entry_list.get_first_child():
            self.image_entry_list.remove(child)

    def _extract_selected_partition(self, _button: Gtk.Button) -> None:
        image_url = self.image_extract_url.get_text().strip() if hasattr(self, "image_extract_url") else ""
        if image_url:
            image_id = self.image_extract_image_id.get_text().strip()
            selector = self.image_extract_selector.get_text().strip()
            if not image_id or not selector:
                self.image_result.set_text(self.tr("image_select_image") + " · " + self.tr("image_partition"))
                return
            if len(image_id) > 128 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
                self.image_result.set_text(self.tr("image_select_image"))
                return
            if len(selector) > 256:
                self.image_result.set_text(self.tr("image_partition"))
                return
            image = {"image_id": image_id}
        else:
            try:
                image, _index, selector = self._selected_image_partition()
            except ValueError as exc:
                self.image_result.set_text(str(exc))
                return
        repository_id = self._image_repository_id()
        repository = next((item for item in getattr(self, "image_repositories", []) if item.get("id") == repository_id), None)
        if repository and repository.get("read_only"):
            self.image_result.set_text(self.tr("image_extract_readonly"))
            return
        if repository and repository.get("_repository_kind") == "remote" and (not repository.get("mounted") or not repository.get("verified")):
            self.image_result.set_text(self.tr("image_extract_remote_unverified"))
            return
        params = {"image_id": image["image_id"], "selector": selector}
        if image_url:
            params["image_url"] = image_url
        passphrase = self.image_passphrase.get_text() if hasattr(self, "image_passphrase") else ""
        if passphrase:
            params["decrypt_passphrase"] = True
            self.image_passphrase.set_text("")
        if repository_id:
            params["repository_id"] = repository_id
        self.image_result.set_text(self.tr("image_request_extract"))
        self._image_action_generation = getattr(self, "_image_action_generation", 0) + 1
        request_generation = self._image_action_generation
        page_generation = self._image_page_generation
        window_generation = self._image_window_page_generation
        catalog_generation = self._image_catalog_generation
        self.api.submit(
            "extract_partition_image", params,
            on_success=lambda result: self._image_extraction_accepted(result, page_generation, window_generation, catalog_generation, request_generation, passphrase),
            on_error=lambda error: self._image_page_failed(error, page_generation, window_generation),
        )

    def _image_extraction_accepted(self, result: dict[str, Any], page_generation: int | None = None, window_generation: int | None = None, catalog_generation: int | None = None, request_generation: int | None = None, passphrase: str = "") -> None:
        operation_id = result.get("operation_id")
        if not isinstance(operation_id, str) or not operation_id:
            self._image_extraction_errors = getattr(self, "_image_extraction_errors", [])
            self._image_extraction_errors.append(self.tr("image_missing_operation_id"))
            if self._image_view_is_current(page_generation, window_generation, catalog_generation):
                self.image_result.set_text(self.tr("image_missing_operation_id"))
            return
        self._image_operation_results = getattr(self, "_image_operation_results", {})
        self._image_operation_results[operation_id] = {"accepted": result, "status": None}
        if request_generation == getattr(self, "_image_action_generation", None):
            self._latest_image_operation_id = operation_id
        if not self._image_view_is_current(page_generation, window_generation, catalog_generation) or request_generation != getattr(self, "_image_action_generation", None):
            return
        self.image_operation_id = operation_id
        self.image_cancel.set_sensitive(True)
        self.image_result.set_text(self.tr("image_extraction_accepted") + operation_id)
        if passphrase:
            self.api.submit(
                "provide_capture_passphrase",
                {"operation_id": operation_id, "passphrase": passphrase},
                on_success=lambda _response: None,
                on_error=lambda error: self.api.submit(
                    "cancel_local_operation", {"operation_id": operation_id},
                    on_success=lambda _result: self._image_page_failed(error, page_generation, window_generation),
                    on_error=lambda _cancel_error: self._image_page_failed(error, page_generation, window_generation),
                ),
            )
        GLib.timeout_add_seconds(1, lambda: self._poll_image_extraction(operation_id, page_generation, window_generation))

    def _poll_image_extraction(self, operation_id: str | None = None, page_generation: int | None = None, window_generation: int | None = None) -> bool:
        operation_id = operation_id or getattr(self, "image_operation_id", None)
        if not operation_id:
            return GLib.SOURCE_REMOVE
        self.api.submit(
            "local_operation_status", {"operation_id": operation_id},
            on_success=lambda status: self._show_image_extraction_status(status, operation_id, page_generation, window_generation),
            on_error=lambda error: self._image_extraction_status_failed(error, operation_id, page_generation, window_generation),
        )
        return GLib.SOURCE_REMOVE

    def _show_image_extraction_status(self, status: dict[str, Any], operation_id: str | None = None, page_generation: int | None = None, window_generation: int | None = None) -> None:
        operation_id = operation_id or status.get("operation_id")
        if not self._image_view_is_current(page_generation, window_generation) or operation_id != getattr(self, "image_operation_id", None):
            return
        if status.get("operation_id") not in (None, operation_id):
            self._image_extraction_errors = getattr(self, "_image_extraction_errors", [])
            self._image_extraction_errors.append(self.tr("image_status_mismatch_error"))
            self.image_result.set_text(self.tr("image_status_mismatch").format(operation_id=operation_id))
            GLib.timeout_add_seconds(
                5, lambda: self._poll_image_extraction(operation_id, page_generation, window_generation)
            )
            return
        self._image_operation_results = getattr(self, "_image_operation_results", {})
        self._image_operation_results.setdefault(operation_id, {})["status"] = status
        events = status.get("events") or []
        event = next((item for item in reversed(events) if item.get("state") == "progress"), None)
        details = event.get("details", {}) if event else {}
        total, done = details.get("bytes_total"), details.get("bytes_done", 0)
        progress = f" · {round(done / total * 100, 1)}%" if isinstance(total, int) and total > 0 and isinstance(done, int) else ""
        state = status.get("state", "unknown")
        self.image_result.set_text(self.tr("image_extraction_status_prefix") + f"{operation_id}: {state}{progress}")
        if state in {"completed", "failed", "cancelled", "interrupted"}:
            terminal = events[-1].get("details", {}) if events else {}
            self.image_result.set_text(self.tr("image_extraction_terminal_prefix") + f"{state}: {terminal.get('error') or terminal.get('reason') or terminal}")
            self.image_cancel.set_sensitive(False)
            self.image_operation_id = None
            if getattr(self, "_latest_image_operation_id", None) == operation_id:
                self._latest_image_operation_id = None
        else:
            GLib.timeout_add_seconds(2, lambda: self._poll_image_extraction(operation_id, page_generation, window_generation))

    def _image_extraction_status_failed(self, error: Exception, operation_id: str | None = None, page_generation: int | None = None, window_generation: int | None = None) -> None:
        self._image_extraction_errors = getattr(self, "_image_extraction_errors", [])
        self._image_extraction_errors.append(str(error))
        if not self._image_view_is_current(page_generation, window_generation) or operation_id != getattr(self, "image_operation_id", None):
            return
        self.image_result.set_text(self.tr("image_progress_query_failed_prefix") + str(error))
        GLib.timeout_add_seconds(5, lambda: self._poll_image_extraction(operation_id, page_generation, window_generation))

    def _cancel_image_extraction(self, _button: Gtk.Button) -> None:
        operation_id = getattr(self, "image_operation_id", None)
        if operation_id:
            self.image_cancel.set_sensitive(False)
            page_generation = self._image_page_generation
            window_generation = self._image_window_page_generation
            self.api.submit("cancel_local_operation", {"operation_id": operation_id}, on_success=lambda _result: None, on_error=lambda error: self._image_cancel_failed(error, operation_id, page_generation, window_generation))

    def _image_cancel_failed(self, error: Exception, operation_id: str, page_generation: int, window_generation: int) -> None:
        self._image_cancel_errors = getattr(self, "_image_cancel_errors", {})
        self._image_cancel_errors[operation_id] = str(error)
        if self._image_view_is_current(page_generation, window_generation) and operation_id == getattr(self, "image_operation_id", None):
            self._image_page_failed(error, page_generation, window_generation)

    def _image_page_failed(self, error: Exception, page_generation: int | None = None, window_generation: int | None = None) -> None:
        self._image_page_errors = getattr(self, "_image_page_errors", [])
        self._image_page_errors.append(str(error))
        if page_generation is not None and not self._image_view_is_current(page_generation, window_generation):
            return
        if hasattr(self, "image_catalog_stack"):
            self.image_catalog_error.set_description(
                self.tr("image_repository_query_failed_prefix") + str(error)
            )
            self.image_catalog_stack.set_visible_child_name("error")
        if hasattr(self, "image_result"):
            self.image_result.set_text(self.tr("image_operation_failed_prefix") + str(error))

    def _populate_capture_devices(self, inventory: dict[str, Any]) -> None:
        self.capture_inventory = inventory
        self.capture_inventory_devices = self._flatten_devices(inventory.get("devices"))
        self.capture_answer_partitions = [
            item for item in self.capture_inventory_devices
            if item.get("type") == "part" and isinstance(item.get("path"), str)
        ]
        partition_labels = [
            f'{item["path"]} · {item.get("label") or item.get("filesystem") or "partition"}'
            for item in self.capture_answer_partitions
        ]
        self.capture_answer_partition.set_model(Gtk.StringList.new(
            partition_labels or [self.tr("local_answer_no_partitions")]
        ))
        self.capture_answer_partition.set_selected(0)
        self.capture_answer_button.set_sensitive(bool(self.capture_answer_partitions))
        self.capture_answer_status.set_text(
            self.tr("local_answer_select_partition") if self.capture_answer_partitions
            else self.tr("local_answer_no_partitions")
        )
        self._capture_mode_changed(self.capture_kind, None)

    def _populate_capture_images(self, result: dict[str, Any]) -> None:
        self.capture_images = [item for item in result.get("images", []) if isinstance(item, dict) and item.get("image_id")]
        self._update_capture_image_options()

    def _update_capture_image_options(self) -> None:
        operation_id = self._selected_capture_operation_id()
        expected_type = {
            "restore_disk": "disk",
            "restore_partition": "partition",
            "restore_logical_volume": "logical_volume",
            "restore_stratis_filesystem": "stratis_filesystem",
            "restore_proportional_disk": "disk",
            "build_recovery_iso": "disk",
            "build_deployment_bundle": "disk",
        }.get(operation_id)
        previous_id = None
        current = getattr(self, "capture_selectable_images", [])
        selected = self.capture_image_select.get_selected()
        if selected < len(current):
            previous_id = current[selected].get("image_id")
        images = [
            item for item in getattr(self, "capture_images", [])
            if expected_type is not None and item.get("image_type") == expected_type
        ]
        self.capture_selectable_images = images
        labels = [
            str(item.get("image_id")) + " · " + str(item.get("image_type")) + " · "
            + str(item.get("source_size_bytes", 0)) + " bytes"
            for item in images
        ]
        self.capture_image_select.set_model(Gtk.StringList.new(labels or [self.tr("capture_no_compatible_images")]))
        selected_index = next(
            (i for i, item in enumerate(images) if item.get("image_id") == previous_id), 0
        )
        self.capture_image_select.set_selected(selected_index)

    def _populate_capture_mountable_devices(self, inventory: dict[str, Any]) -> None:
        self.capture_mountable_devices = [
            item for item in self._flatten_devices(inventory.get("devices"))
            if item.get("type") == "part" and item.get("path") and item.get("uuid")
            and item.get("filesystem") in {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs"}
            and not item.get("mountpoints")
        ]
        labels = [
            f'{item.get("path")} · {item.get("filesystem")} · {item.get("size", "")}'
            for item in self.capture_mountable_devices
        ]
        self.capture_local_device.set_model(Gtk.StringList.new(labels or [self.tr("local_repo_no_devices")]))
        self.capture_local_device.set_selected(0)

    def _mount_selected_capture_repository(self, _button: Gtk.Button) -> None:
        devices = getattr(self, "capture_mountable_devices", [])
        index = self.capture_local_device.get_selected()
        if index >= len(devices):
            self.capture_wizard_status.set_text(self.tr("local_repo_select_device"))
            return
        self.api.submit(
            "mount_local_repository", {"device": devices[index].get("path")},
            on_success=lambda _result: self._refresh_capture_local_repositories(),
            on_error=lambda error: self.capture_wizard_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _unmount_selected_capture_repository(self, _button: Gtk.Button) -> None:
        index = self.capture_repository.get_selected()
        repositories = getattr(self, "capture_repositories", [])
        if index >= len(repositories):
            self.capture_wizard_status.set_text(self.tr("local_repo_select_repository"))
            return
        repository = repositories[index]
        if repository.get("_kind") != "local-partition":
            self.capture_wizard_status.set_text(self.tr("local_repo_managed_only"))
            return
        self.api.submit(
            "unmount_local_repository", {"repository_id": repository.get("id")},
            on_success=lambda _result: self._refresh_capture_local_repositories(),
            on_error=lambda error: self.capture_wizard_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _refresh_capture_local_repositories(self) -> None:
        self.api.submit(
            "local_repositories", on_success=self._populate_capture_local_repositories,
            on_error=lambda error: self.capture_wizard_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )
        self.api.submit(
            "inventory", on_success=self._populate_capture_mountable_devices,
            on_error=lambda error: self.capture_wizard_status.set_text(self.tr("image_operation_failed_prefix") + str(error)),
        )

    def _populate_capture_local_repositories(self, result: dict[str, Any]) -> None:
        self._capture_local_repositories = [
            item for item in result.get("repositories", [])
            if isinstance(item, dict) and item.get("id") and item.get("verified")
        ]
        self._finish_capture_repository_loading()

    def _populate_capture_repositories(self, result: dict[str, Any]) -> None:
        self._capture_remote_repositories = [
            item for item in result.get("repositories", [])
            if isinstance(item, dict) and item.get("id") and item.get("mounted") and item.get("verified")
        ]
        self._finish_capture_repository_loading()

    def _populate_capture_s3_repositories(self, result: dict[str, Any]) -> None:
        self._capture_s3_repositories = [
            item for item in result.get("repositories", [])
            if isinstance(item, dict) and item.get("id")
        ]
        self._finish_capture_repository_loading()

    def _finish_capture_repository_loading(self) -> None:
        local = getattr(self, "_capture_local_repositories", None)
        remote = getattr(self, "_capture_remote_repositories", None)
        s3 = getattr(self, "_capture_s3_repositories", None)
        if local is None or remote is None or s3 is None:
            return
        self.capture_repositories = [{"id": None, "_kind": "local"}] + [
            {**item, "_kind": "local-partition"} for item in local
        ] + [{**item, "_kind": "remote"} for item in remote] + [{**item, "_kind": "s3"} for item in s3]
        labels = [self.tr("repo_local")] + [
            f'{item.get("id")} · {item.get("filesystem")} · {item.get("mountpoint")}'
            for item in local
        ] + [
            f'{item.get("id")} · {item.get("provider")} · {self.tr("repo_mounted_verified_suffix")}'
            for item in remote
        ] + [
            f'{item.get("id")} · S3' + (" · " + self.tr("image_read_only_suffix") if item.get("read_only") else "")
            for item in s3
        ]
        self.capture_repository.set_model(Gtk.StringList.new(labels))
        self.capture_repository.set_selected(0)
        self._capture_repository_changed(self.capture_repository, None)

    def _capture_repository_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        self._capture_catalog_generation = getattr(self, "_capture_catalog_generation", 0) + 1
        generation = self._capture_catalog_generation
        page_generation = self._capture_page_generation
        index = self.capture_repository.get_selected()
        repositories = getattr(self, "capture_repositories", [])
        selected_repository = repositories[index] if index < len(repositories) else {}
        self._set_local_network_setup_visible(selected_repository.get("_kind") in {"remote", "s3"})
        self.capture_images = []
        self.capture_selectable_images = []
        self.capture_image_select.set_model(Gtk.StringList.new([self.tr("cap_loading_images")]))
        self.capture_image_select.set_selected(0)
        if index < len(repositories) and repositories[index].get("id"):
            self.api.submit(
                "repository_images", {"repository_id": repositories[index]["id"]},
                on_success=lambda response: self._populate_capture_images(response)
                if page_generation == self._page_generation and generation == self._capture_catalog_generation else None,
                on_error=lambda error: self._capture_failed(error)
                if page_generation == self._page_generation and generation == self._capture_catalog_generation else None,
            )
            return
        self.api.submit(
            "images",
            on_success=lambda response: self._populate_capture_images(response)
            if page_generation == self._page_generation and generation == self._capture_catalog_generation else None,
            on_error=lambda error: self._capture_failed(error)
            if page_generation == self._page_generation and generation == self._capture_catalog_generation else None,
        )

    def _selected_capture_operation_id(self) -> str | None:
        index = self.capture_kind.get_selected()
        if index >= len(getattr(self, "capture_operation_ids", [])):
            return None
        return self.capture_operation_ids[index]

    def _capture_family_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        family_index = self.capture_family.get_selected()
        if family_index >= len(OPERATION_FAMILIES):
            family_index = 0
        family = OPERATION_FAMILIES[family_index]
        if hasattr(self, "remote_clone_action"):
            remote_available = family.family_id in {"clone", "restore"}
            remote_label = (
                self.tr("remote_job_form_restore")
                if family.family_id == "restore"
                else self.tr("remote_job_form_clone")
            ) + " · Live a Live"
            self.remote_clone_action.set_visible(remote_available)
            self.remote_clone_action.set_title(remote_label)
            self.remote_clone_button.set_label(remote_label)
        operations = operations_for_family(family.family_id)
        self.capture_operation_ids = [item.operation_id for item in operations]
        self.capture_kind.set_model(Gtk.StringList.new([
            self.tr(item.label_key) for item in operations
        ] or [self.tr("workflow_no_operations")]))
        self.capture_kind.set_selected(0)
        self.capture_kind.set_sensitive(bool(operations))
        self._capture_mode_changed(self.capture_kind, None)
        if hasattr(self, "capture_wizard_groups"):
            self._set_capture_wizard_step(0)

    def _set_capture_operation(self, operation_id: str) -> None:
        family_id = family_for_operation(operation_id)
        family_index = next(
            index for index, family in enumerate(OPERATION_FAMILIES)
            if family.family_id == family_id
        )
        self.capture_family.set_selected(family_index)
        if operation_id in self.capture_operation_ids:
            self.capture_kind.set_selected(self.capture_operation_ids.index(operation_id))
        if hasattr(self, "capture_wizard_groups"):
            self._set_capture_wizard_step(1)

    def _capture_wizard_has_options(self) -> bool:
        return self._selected_capture_operation_id() in {
            "capture_disk", "capture_partition", "capture_logical_volume",
            "capture_stratis_filesystem", "capture_btrfs_subvolume",
            "receive_btrfs_subvolume", "recover_disk", "finalize_recovery",
        }

    def _capture_wizard_stages(self) -> tuple[tuple[str, ...], ...]:
        operation_id = self._selected_capture_operation_id()
        stages: list[tuple[str, ...]] = [("selection",), ("devices",)]
        if self._capture_wizard_has_options():
            option_groups = ["format"]
            if operation_id in {"capture_btrfs_subvolume", "receive_btrfs_subvolume"}:
                option_groups.append("btrfs")
            if operation_id == "recover_disk":
                option_groups.append("recovery")
            stages.append(tuple(option_groups))
        stages.append(("review", "execution"))
        return tuple(stages)

    def _set_capture_wizard_step(self, step: int) -> None:
        wizard = getattr(self, "capture_wizard", None)
        if wizard is None:
            return
        wizard.configure(self._capture_wizard_stages(), step=step)
        self.capture_wizard_step = wizard.step
        if wizard.step == len(wizard.stages) - 1:
            self._update_capture_review_summary()

    def _advance_capture_wizard(self, _button: Gtk.Button) -> None:
        self.capture_wizard.advance()
        self.capture_wizard_step = self.capture_wizard.step
        if self.capture_wizard.step == len(self.capture_wizard.stages) - 1:
            self._update_capture_review_summary()

    @staticmethod
    def _selected_dropdown_text(dropdown: Gtk.DropDown) -> str:
        item = dropdown.get_selected_item()
        return item.get_string() if item is not None else ""

    def _update_capture_review_summary(self) -> None:
        operation_id = self._selected_capture_operation_id()
        lines = [self.tr("cap_review_operation") + ": " + self._selected_dropdown_text(self.capture_kind)]
        if self.capture_source.get_visible():
            lines.append(self.tr("cap_review_source") + ": " + self._selected_dropdown_text(self.capture_source))
        if self.capture_target.get_visible():
            lines.append(self.tr("cap_review_destination") + ": " + self._selected_dropdown_text(self.capture_target))
        if self.capture_batch_targets_row.get_visible():
            lines.append(self.tr("cap_review_destinations") + ": " + self.capture_batch_targets.get_text().strip())
        if self.capture_image_select.get_visible():
            lines.append(self.tr("cap_review_image") + ": " + self._selected_dropdown_text(self.capture_image_select))
        if self.capture_repository_label.get_visible():
            lines.append(self.tr("cap_image_repository") + ": " + self._selected_dropdown_text(self.capture_repository))
        image_id = self.capture_image_id.get_text().strip()
        if image_id and self.capture_image_id_label.get_visible():
            lines.append(self.tr("cap_image_id") + ": " + image_id)
        if self.capture_format_label.get_visible():
            lines.append(self.tr("cap_image_format") + ": " + self._selected_dropdown_text(self.capture_format))
        if self.capture_compression_row.get_visible():
            lines.append(self.tr("cap_compression") + ": " + self._selected_dropdown_text(self.capture_compression))
        if self.capture_passphrase_toggle_row.get_visible():
            lines.append(self.tr("cap_passphrase") + ": " + ("✓" if self.capture_passphrase_toggle.get_active() else "—"))
        if operation_id in {"clone_disk", "clone_disk_batch", "clone_partition", "restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "restore_proportional_disk"}:
            lines.append(self.tr("cap_review_overwrite"))
        self.capture_review_summary.set_text("\n".join(lines))

    def _capture_image_url_changed(self, *_args: Any) -> None:
        if not hasattr(self, "capture_image_id_label"):
            return
        operation_id = self._selected_capture_operation_id()
        has_url = bool(self.capture_image_url.get_text().strip())
        is_restore = operation_id in {"restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem"}
        self.capture_image_id_label.set_visible(is_restore and has_url)
        self.capture_image_select_label.set_visible((is_restore and not has_url) or operation_id in {"build_recovery_iso", "build_deployment_bundle"})

    def _capture_mode_changed(self, _dropdown: Gtk.DropDown, _pspec: Any) -> None:
        operation_id = self._selected_capture_operation_id()
        self._update_capture_image_options()
        is_btrfs_capture = operation_id == "capture_btrfs_subvolume"
        is_btrfs_receive = operation_id == "receive_btrfs_subvolume"
        is_recovery = operation_id == "recover_disk"
        is_finalize = operation_id == "finalize_recovery"
        is_restore = operation_id in {"restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "restore_proportional_disk"}
        is_shared_answer_restore = operation_id in {"restore_disk", "restore_partition"}
        self.capture_answer_group.set_visible(is_shared_answer_restore)
        is_proportional = operation_id == "restore_proportional_disk"
        is_clone = operation_id in {"clone_disk", "clone_partition", "clone_disk_batch"}
        is_batch_clone = operation_id == "clone_disk_batch"
        is_recovery_iso = operation_id == "build_recovery_iso"
        is_bundle = operation_id == "build_deployment_bundle"
        if operation_id == "capture_disk":
            guidance_key = "cap_guidance_capture_disk"
        elif operation_id == "capture_partition":
            guidance_key = "cap_guidance_capture_partition"
        elif is_restore:
            guidance_key = "cap_guidance_restore"
        elif is_batch_clone:
            guidance_key = "cap_guidance_batch"
        elif is_clone:
            guidance_key = "cap_guidance_clone"
        elif is_recovery or is_finalize:
            guidance_key = "cap_guidance_recovery"
        else:
            guidance_key = "cap_guidance_other"
        self.capture_workflow_hint.set_text(self.tr(guidance_key))
        is_image_build = is_recovery_iso or is_bundle
        source_visible = not (is_btrfs_capture or is_btrfs_receive or is_finalize or (is_restore and not is_proportional) or is_image_build)
        self.capture_source_label.set_visible(source_visible)
        self.capture_source.set_visible(source_visible)
        self.capture_target_label.set_visible((is_restore or is_clone) and not is_batch_clone)
        self.capture_target.set_visible((is_restore or is_clone) and not is_batch_clone)
        self.capture_batch_targets_row.set_visible(is_batch_clone)
        self.capture_image_select_label.set_visible(is_restore)
        self.capture_image_select.set_visible(is_restore)
        self.capture_confirmation_label.set_visible(is_restore or is_clone or is_recovery_iso)
        self.capture_confirmation.set_visible(is_restore or is_clone or is_recovery_iso)
        image_id_visible = not (is_restore or is_clone or is_image_build) or (is_restore and bool(self.capture_image_url.get_text().strip()))
        self.capture_image_id_label.set_visible(image_id_visible)
        self.capture_image_url_row.set_visible(is_restore and not is_proportional)
        self.capture_image_id.set_visible(image_id_visible)
        self.capture_repository_label.set_visible(not is_clone)
        self.capture_base_iso_label.set_visible(is_image_build)
        self.capture_target_wwn_row.set_visible(is_recovery_iso)
        self.capture_target_serial_row.set_visible(is_recovery_iso)
        self.capture_bundle_name_label.set_visible(is_bundle)
        self.capture_deployment_job_label.set_visible(is_bundle)
        self.capture_image_select_label.set_visible((is_restore and not bool(self.capture_image_url.get_text().strip())) or is_image_build)
        self.capture_image_select.set_visible(is_restore or is_image_build)
        self.capture_btrfs_source_row.set_visible(is_btrfs_capture)
        self.capture_btrfs_parent_row.set_visible(is_btrfs_capture)
        self.capture_btrfs_target_row.set_visible(is_btrfs_receive)
        self.capture_btrfs_receive_parent_row.set_visible(is_btrfs_receive)
        self.capture_retry_row.set_visible(is_recovery)
        self.capture_resume_row.set_visible(is_recovery)
        if operation_id in {"capture_disk", "recover_disk", "clone_disk", "clone_disk_batch", "restore_proportional_disk"}:
            self.capture_devices = [d for d in self.capture_inventory_devices if d.get("type") == "disk" and isinstance(d.get("path"), str)]
            label = self.tr("cap_disks") if operation_id == "capture_disk" else self.tr("cap_disks_for_ddrescue") if operation_id == "recover_disk" else self.tr("cap_proportional_source_disks") if operation_id == "restore_proportional_disk" else self.tr("cap_clone_source_disks")
        elif operation_id in {"capture_partition", "clone_partition"}:
            self.capture_devices = [d for d in self.capture_inventory_devices if d.get("type") == "part" and isinstance(d.get("path"), str)]
            label = self.tr("cap_partitions")
        elif operation_id in {"capture_logical_volume", "restore_logical_volume"}:
            self.capture_devices = self._flatten_logical_volumes(self.capture_inventory)
            label = self.tr("cap_healthy_lvm_volumes")
        elif operation_id in {"capture_stratis_filesystem", "restore_stratis_filesystem"}:
            self.capture_devices = [d for d in self.capture_inventory_devices if d.get("type") == "dm" and str(d.get("filesystem") or "").lower() == "xfs" and isinstance(d.get("path"), str)]
            label = self.tr("cap_stratis_xfs")
        elif operation_id in {"capture_btrfs_subvolume", "receive_btrfs_subvolume"}:
            self.capture_devices = []
            label = self.tr("cap_btrfs_subvolumes_manual")
        elif operation_id in {"restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "receive_btrfs_subvolume"}:
            device_type = "disk" if operation_id == "restore_disk" else "part"
            self.capture_devices = [d for d in self.capture_inventory_devices if d.get("type") == device_type and isinstance(d.get("path"), str)]
            label = self.tr("cap_restore_target_disks") if operation_id == "restore_disk" else self.tr("cap_restore_target_partitions")
        elif operation_id in {"build_recovery_iso", "build_deployment_bundle"}:
            self.capture_devices = []
            label = self.tr("cap_recovery_deployment_artifacts")
        else:
            self.capture_devices = []
            label = self.tr("cap_recovery_finalization")
        labels = [str(d.get("path")) + " · " + str(d.get("model") or d.get("lvm_name") or d.get("type")) for d in self.capture_devices]
        self.capture_source.set_model(Gtk.StringList.new(labels or [self.tr("cap_no_compatible_devices")]))
        self.capture_source.set_selected(0)
        target_type = "disk" if operation_id in {"restore_disk", "clone_disk", "clone_disk_batch", "restore_proportional_disk"} else "part"
        self.capture_target_devices = (self._flatten_logical_volumes(self.capture_inventory) if operation_id == "restore_logical_volume" else [d for d in self.capture_inventory_devices if d.get("type") == "dm" and str(d.get("filesystem") or "").lower() == "xfs" and isinstance(d.get("path"), str)] if operation_id == "restore_stratis_filesystem" else [d for d in self.capture_inventory_devices if d.get("type") == target_type and isinstance(d.get("path"), str)])
        target_labels = [str(d.get("path")) + " · " + str(d.get("model") or d.get("type")) for d in self.capture_target_devices]
        self.capture_target.set_model(Gtk.StringList.new(target_labels or [self.tr("cap_no_compatible_targets")]))
        self.capture_target.set_selected(0)
        self.capture_summary.set_text(self.tr("cap_detected_count").format(label=label, count=len(self.capture_devices)))
        self.capture_format_label.set_visible(operation_id == "capture_disk")
        qcow2_selected = operation_id == "capture_disk" and self.capture_format.get_selected() == 0
        self.capture_compression_row.set_visible(
            operation_id not in {"receive_btrfs_subvolume", "recover_disk", "finalize_recovery", "restore_disk", "restore_partition", "restore_logical_volume", "clone_disk", "clone_partition", "restore_stratis_filesystem", "build_recovery_iso", "build_deployment_bundle", "restore_proportional_disk"}
            and not qcow2_selected
        )
        recipient_encryption_visible = False
        passphrase_encryption_visible = operation_id in {"capture_disk", "capture_partition", "capture_logical_volume", "capture_stratis_filesystem", "capture_btrfs_subvolume", "restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "receive_btrfs_subvolume"}
        decrypt_passphrase_mode = operation_id in {"restore_disk", "restore_partition"}
        previous_mode = getattr(self, "_capture_passphrase_decrypt_mode", False)
        if previous_mode != decrypt_passphrase_mode:
            self.capture_passphrase_toggle.set_active(False)
            self.capture_passphrase.set_text("")
        self._capture_passphrase_decrypt_mode = decrypt_passphrase_mode
        self.capture_passphrase_toggle.set_label(self.tr("cap_passphrase"))
        self.capture_passphrase_toggle_row.set_title(self.tr("cap_passphrase"))
        self.capture_passphrase_toggle_row.set_visible(passphrase_encryption_visible)
        self.capture_passphrase_row.set_visible(passphrase_encryption_visible and self.capture_passphrase_toggle.get_active())
        # The one-shot phrase is scoped to one disk/partition operation.
        if not passphrase_encryption_visible:
            self.capture_passphrase.set_text("")
        self.capture_image_id_label.set_title(self.tr("cap_stream_id_title") if operation_id in {"capture_btrfs_subvolume", "receive_btrfs_subvolume"} else self.tr("cap_recovery_job_id_title") if operation_id == "finalize_recovery" else self.tr("cap_recovery_id_title") if operation_id == "recover_disk" else self.tr("cap_image_id_title"))
        start_label = self.tr("cap_receive_btrfs") if operation_id == "receive_btrfs_subvolume" else self.tr("cap_start_ddrescue_recovery") if operation_id == "recover_disk" else self.tr("cap_finalize_ddrescue_recovery") if operation_id == "finalize_recovery" else self.tr("cap_proportional_restore") if is_proportional else self.tr("cap_start_restore") if is_restore else self.tr("cap_start_clone") if is_clone else self.tr("cap_build_recovery_iso") if is_recovery_iso else self.tr("cap_build_deployment_bundle") if is_bundle else self.tr("cap_start_capture_label").format(label=label.lower())
        self.capture_start.set_label(start_label)
        self._update_capture_confirmation_hint()
        if hasattr(self, "capture_wizard_groups"):
            self._set_capture_wizard_step(self.capture_wizard_step)

    def _update_capture_confirmation_hint(self, _widget: Gtk.DropDown | None = None, _pspec: Any = None) -> None:
        operation_id = self._selected_capture_operation_id()
        phrase = ""
        if operation_id == "build_recovery_iso":
            index = self.capture_image_select.get_selected()
            images = getattr(self, "capture_selectable_images", [])
            if index < len(images):
                phrase = "BUILD " + str(images[index].get("image_id") or "")
        elif operation_id == "clone_disk_batch":
            source_index = self.capture_source.get_selected()
            sources = getattr(self, "capture_devices", [])
            source = str(sources[source_index].get("path") or "") if source_index < len(sources) else ""
            targets = [item.strip() for item in self.capture_batch_targets.get_text().split(",") if item.strip()]
            if source and targets:
                phrase = "CLONE " + source + " TO " + ", ".join(targets)
        elif operation_id in {"restore_disk", "restore_partition", "restore_logical_volume", "clone_disk", "clone_partition", "restore_stratis_filesystem", "restore_proportional_disk"}:
            target_index = self.capture_target.get_selected()
            targets = getattr(self, "capture_target_devices", [])
            if target_index < len(targets):
                target = str(targets[target_index].get("path") or "")
                if target:
                    phrase = "ERASE " + target
                    if operation_id == "clone_partition":
                        source_index = self.capture_source.get_selected()
                        sources = getattr(self, "capture_devices", [])
                        if source_index < len(sources):
                            source = str(sources[source_index].get("path") or "")
                            if source:
                                phrase += " FROM " + source
        self.capture_confirmation.set_placeholder_text(
            phrase if phrase else self.tr("cap_confirmation_select_target")
        )

    def _capture_encryption_changed(self, widget: Gtk.CheckButton) -> None:
        if not widget.get_active():
            self.capture_passphrase.set_text("")
        self._capture_mode_changed(self.capture_kind, None)

    def _flatten_logical_volumes(self, inventory: dict[str, Any]) -> list[dict[str, Any]]:
        groups = inventory.get("volume_topology", {}).get("volume_groups", [])
        volumes = [v for group in groups if group.get("status") == "healthy" for v in group.get("logical_volumes", [])]
        identity_counts: dict[str, int] = {}
        for volume in volumes:
            identity = volume.get("major_minor")
            if identity:
                identity_counts[identity] = identity_counts.get(identity, 0) + 1
        result = []
        for group in groups:
            if group.get("status") != "healthy":
                continue
            for volume in group.get("logical_volumes", []):
                identity, size = volume.get("major_minor"), volume.get("size_bytes")
                if volume.get("hidden") or volume.get("snapshot") or not identity or identity_counts.get(identity) != 1 or not isinstance(size, int) or size <= 0 or volume.get("health") not in (None, "", "-", "ok", "healthy"):
                    continue
                matches = [d for d in self.capture_inventory_devices if d.get("major_minor") == identity]
                if len(matches) == 1:
                    result.append({**matches[0], "path": volume.get("path"), "lvm_name": volume.get("name"), "size_bytes": size})
        return result

    def _confirm_destructive_capture(self, summary: str, submit: Any) -> None:
        """Show an explicit impact review before submitting a destructive operation."""
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text=self.tr("cap_destructive_confirmation"),
        )
        dialog.format_secondary_text(summary)
        dialog.connect("response", self._on_destructive_capture_review_response, submit)
        dialog.present()

    def _on_destructive_capture_review_response(
        self, dialog: Gtk.MessageDialog, response: int, submit: Any
    ) -> None:
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            self.capture_result.set_text(self.tr("cap_operation_review_cancelled"))
            return
        submit()

    def _start_disk_capture(self, _button: Gtk.Button) -> None:
        import re
        index = self.capture_source.get_selected()
        image_id = self.capture_image_id.get_text().strip()
        operation_id = self._selected_capture_operation_id()
        # Every operation branch can share the submission path below; keep the
        # optional one-shot secret defined even for restore/clone operations.
        capture_passphrase = ""
        if operation_id in {"build_recovery_iso", "build_deployment_bundle"}:
            image_index = self.capture_image_select.get_selected()
            repository_index = self.capture_repository.get_selected()
            if image_index >= len(getattr(self, "capture_selectable_images", [])) or repository_index >= len(getattr(self, "capture_repositories", [])):
                self.capture_result.set_text(self.tr("cap_select_image_repository_required"))
                return
            image = self.capture_selectable_images[image_index]
            repository = self.capture_repositories[repository_index]
            if image.get("image_type") != "disk":
                self.capture_result.set_text(self.tr("cap_full_disk_image_required"))
                return
            if not repository.get("mounted") or not repository.get("verified") or repository.get("read_only"):
                self.capture_result.set_text(self.tr("cap_repository_writable_required"))
                return
            base_iso = self.capture_base_iso.get_text().strip()
            if not base_iso.startswith("/") or not base_iso.lower().endswith(".iso"):
                self.capture_result.set_text(self.tr("cap_absolute_iso_required"))
                return
            params = {"image_id": image["image_id"], "repository_id": repository["id"]}
            if operation_id == "build_recovery_iso":
                expected = "BUILD " + image["image_id"]
                if self.capture_confirmation.get_text() != expected:
                    self.capture_result.set_text(self.tr("cap_confirmation_prefix") + expected)
                    return
                target_wwn = self.capture_target_wwn.get_text().strip() or None
                target_serial = self.capture_target_serial.get_text().strip() or None
                if not target_wwn and not target_serial:
                    self.capture_result.set_text(self.tr("cap_target_identity_required"))
                    return
                params.update(base_iso_path=base_iso, target_wwn=target_wwn, target_serial=target_serial, confirm_build=expected)
                action = "build_recovery_iso"
            else:
                import json
                buffer = self.capture_deployment_job.get_buffer()
                job_text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
                try:
                    deployment_job = json.loads(job_text)
                except json.JSONDecodeError as exc:
                    self.capture_result.set_text(self.tr("cap_deployment_job_json_invalid_prefix") + str(exc))
                    return
                if not isinstance(deployment_job, dict):
                    self.capture_result.set_text(self.tr("cap_deployment_job_json_object"))
                    return
                bundle_name = self.capture_bundle_name.get_text().strip()
                if not bundle_name:
                    self.capture_result.set_text(self.tr("cap_bundle_name_required"))
                    return
                params.update(base_iso_path=base_iso, bundle_name=bundle_name, deployment_job=deployment_job)
                action = "build_deployment_bundle"
            self.capture_start.set_sensitive(False)
            self.capture_result.set_text(self.tr("cap_requesting_generation"))
            self._submit_capture_operation(action, params)
            return
        if operation_id == "clone_disk_batch":
            source_index = self.capture_source.get_selected()
            sources = getattr(self, "capture_devices", [])
            if source_index >= len(sources):
                self.capture_result.set_text(self.tr("cap_distinct_devices_required"))
                return
            source = str(sources[source_index].get("path") or "")
            targets = [item.strip() for item in self.capture_batch_targets.get_text().split(",") if item.strip()]
            available_targets = {str(item.get("path")) for item in getattr(self, "capture_target_devices", [])}
            if not targets or any(target not in available_targets for target in targets) or len(targets) != len(set(targets)) or source in targets or len(targets) > 32:
                self.capture_result.set_text(self.tr("cap_distinct_devices_required"))
                return
            source_device = sources[source_index]
            target_by_path = {str(item.get("path")): item for item in getattr(self, "capture_target_devices", [])}
            try:
                validate_clone_device_compatibility(
                    source_device, [target_by_path[target] for target in targets]
                )
            except OperationPlanError as exc:
                self.capture_result.set_text(self.tr("cap_operation_failed_prefix") + str(exc))
                return
            expected = "CLONE " + source + " TO " + ", ".join(targets)
            confirmation = self.capture_confirmation.get_text()
            if confirmation != expected:
                self.capture_result.set_text(self.tr("cap_confirmation_prefix") + expected)
                return
            source_identity = source_device.get("major_minor")
            target_details = [
                f"{target} ({target_by_path[target].get('major_minor')}, {target_by_path[target].get('size_bytes')} bytes)"
                for target in targets
            ]
            summary = (
                f"{self.tr('cap_review_operation')}: batch disk clone\n"
                f"{self.tr('cap_review_source')}: {source} "
                f"({source_identity}, {source_device.get('size_bytes')} bytes)\n"
                f"{self.tr('cap_review_destinations')} "
                f"({self.tr('cap_review_overwrite')})\n"
                + "\n".join(target_details)
                + f"\n{self.tr('cap_review_confirmation')}: " + expected
            )
            self._confirm_destructive_capture(
                summary,
                lambda: (
                    self.capture_start.set_sensitive(False),
                    self.capture_result.set_text(self.tr("cap_requesting_destructive")),
                    self._submit_capture_operation(
                        "clone_disk_batch",
                        {"source": source, "targets": targets, "confirmation": confirmation},
                    ),
                ),
            )
            return
        if operation_id in {"restore_disk", "restore_partition", "restore_logical_volume", "clone_disk", "clone_partition", "restore_stratis_filesystem", "restore_proportional_disk"}:
            target_index = self.capture_target.get_selected()
            if target_index >= len(getattr(self, "capture_target_devices", [])):
                self.capture_result.set_text(self.tr("cap_compatible_target_required"))
                return
            target = self.capture_target_devices[target_index].get("path")
            confirmation = self.capture_confirmation.get_text()
            if operation_id in {"clone_disk", "clone_partition"}:
                if index >= len(getattr(self, "capture_devices", [])) or self.capture_devices[index].get("path") == target:
                    self.capture_result.set_text(self.tr("cap_distinct_devices_required"))
                    return
                source = self.capture_devices[index]["path"]
                expected = "ERASE " + target if operation_id == "clone_disk" else "ERASE " + target + " FROM " + source
                action = "clone_disk" if operation_id == "clone_disk" else "clone_partition"
                params = {"source": source, "target": target, "confirmation": confirmation}
                try:
                    validate_clone_device_compatibility(
                        self.capture_devices[index], [self.capture_target_devices[target_index]]
                    )
                except OperationPlanError as exc:
                    self.capture_result.set_text(self.tr("cap_operation_failed_prefix") + str(exc))
                    return
            else:
                image_url = self.capture_image_url.get_text().strip() if hasattr(self, "capture_image_url") else ""
                if image_url:
                    if operation_id not in {"restore_disk", "restore_partition"}:
                        self.capture_result.set_text(self.tr("cap_compatible_image_required"))
                        return
                    image_id = self.capture_image_id.get_text().strip()
                    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
                        self.capture_result.set_text(self.tr("cap_image_id"))
                        return
                    image = {"image_id": image_id, "image_type": "disk" if operation_id == "restore_disk" else "partition"}
                else:
                    image_index = self.capture_image_select.get_selected()
                    if image_index >= len(getattr(self, "capture_selectable_images", [])):
                        self.capture_result.set_text(self.tr("cap_compatible_image_required"))
                        return
                    image = self.capture_selectable_images[image_index]
                expected_type = {"restore_disk": "disk", "restore_partition": "partition", "restore_logical_volume": "logical_volume", "restore_stratis_filesystem": "stratis_filesystem", "restore_proportional_disk": "disk"}[operation_id]
                if image.get("image_type") != expected_type:
                    self.capture_result.set_text(self.tr("cap_image_type_mismatch"))
                    return
                if operation_id in {"restore_disk", "restore_partition"} and not image_url:
                    try:
                        validate_restore_target_compatibility(image, self.capture_target_devices[target_index])
                    except OperationPlanError as exc:
                        self.capture_result.set_text(self.tr("cap_operation_failed_prefix") + str(exc))
                        return
                expected = "ERASE " + target
                action = operation_id
                params = {"image_id": image["image_id"], "target": target, "confirmation": confirmation}
                if image_url:
                    params["image_url"] = image_url
                if operation_id == "restore_proportional_disk":
                    if index >= len(getattr(self, "capture_devices", [])):
                        self.capture_result.set_text(self.tr("cap_reference_source_required"))
                        return
                    source_device = self.capture_devices[index]
                    target_device = self.capture_target_devices[target_index]
                    if not source_device.get("major_minor") or not target_device.get("major_minor"):
                        self.capture_result.set_text(self.tr("cap_refresh_inventory_identity"))
                        return
                    if not isinstance(source_device.get("size_bytes"), int) or not isinstance(target_device.get("size_bytes"), int) or target_device["size_bytes"] >= source_device["size_bytes"]:
                        self.capture_result.set_text(self.tr("cap_target_smaller_than_source"))
                        return
                    params.update(source=source_device["path"], source_major_minor=source_device["major_minor"], target_major_minor=target_device["major_minor"])
                repository_index = self.capture_repository.get_selected()
                if not image_url and repository_index < len(getattr(self, "capture_repositories", [])):
                    selected_repository = self.capture_repositories[repository_index]
                    if selected_repository.get("id"):
                        params["repository_id"] = selected_repository["id"]
                if operation_id in {"restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "receive_btrfs_subvolume"} and self.capture_passphrase_toggle.get_active():
                    capture_passphrase = self.capture_passphrase.get_text()
                    if not capture_passphrase:
                        self.capture_result.set_text(self.tr("cap_encryption_phrase_required"))
                        return
                    params["decrypt_passphrase"] = True
            if confirmation != expected:
                self.capture_result.set_text(self.tr("cap_confirmation_prefix") + expected)
                return
            source_device = (
                self.capture_devices[index]
                if operation_id in {"clone_disk", "clone_partition", "restore_proportional_disk"}
                and index < len(getattr(self, "capture_devices", []))
                else None
            )
            image_details = (
                f"{self.tr('cap_review_image')}: {image.get('image_id')} ({image.get('image_type')}, "
                f"{image.get('source_size_bytes')} bytes)"
                if operation_id not in {"clone_disk", "clone_partition"}
                else ""
            )
            source_details = (
                f"Source: {source_device.get('path')} "
                f"({source_device.get('major_minor')}, {source_device.get('size_bytes')} bytes)\n"
                if source_device else ""
            )
            target_device = self.capture_target_devices[target_index]
            summary = (
                f"{self.tr('cap_review_operation')}: {operation_id}\n"
                + source_details.replace("Source:", self.tr("cap_review_source") + ":")
                + image_details + ("\n" if image_details else "")
                + f"{self.tr('cap_review_destination')}: {target} "
                f"({target_device.get('major_minor')}, {target_device.get('size_bytes')} bytes)\n"
                + self.tr("cap_review_warning") + "\n"
                + f"{self.tr('cap_review_confirmation')}: " + expected
            )
            self._confirm_destructive_capture(
                summary,
                lambda: (
                    self.capture_start.set_sensitive(False),
                    self.capture_result.set_text(self.tr("cap_requesting_destructive")),
                    self._submit_capture_operation(action, params, passphrase=capture_passphrase),
                ),
            )
            return
        if operation_id == "finalize_recovery":
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
                self.capture_result.set_text(self.tr("cap_recovery_job_id_required"))
                return
            params = {"job_id": image_id}
            repository_index = self.capture_repository.get_selected()
            if repository_index < len(getattr(self, "capture_repositories", [])):
                selected_repository = self.capture_repositories[repository_index]
                if selected_repository.get("id"):
                    params["repository_id"] = selected_repository["id"]
            self.capture_start.set_sensitive(False)
            self.capture_result.set_text(self.tr("cap_requesting_recovery_finalization"))
            self._submit_capture_operation("finalize_recovery", params)
            return
        if operation_id == "recover_disk":
            if index >= len(getattr(self, "capture_devices", [])) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
                self.capture_result.set_text(self.tr("cap_disk_recovery_id_required"))
                return
            params = {"source": self.capture_devices[index]["path"], "image_id": image_id, "retry_passes": 3, "resume": self.capture_resume.get_active()}
            repository_index = self.capture_repository.get_selected()
            if repository_index < len(getattr(self, "capture_repositories", [])):
                selected_repository = self.capture_repositories[repository_index]
                if selected_repository.get("id"):
                    params["repository_id"] = selected_repository["id"]
            self.capture_start.set_sensitive(False)
            self.capture_result.set_text(self.tr("cap_requesting_ddrescue"))
            self._submit_capture_operation("recover_disk", params)
            return
        if operation_id == "receive_btrfs_subvolume":
            target_directory = self.capture_btrfs_target.get_text().strip()
            parent_path = self.capture_btrfs_receive_parent.get_text().strip()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id) or not target_directory.startswith("/") or (parent_path and not parent_path.startswith("/")):
                self.capture_result.set_text(self.tr("cap_stream_destination_required"))
                return
            params = {"image_id": image_id, "target_directory": target_directory}
            if self.capture_passphrase_toggle.get_active():
                capture_passphrase = self.capture_passphrase.get_text()
                if not capture_passphrase:
                    self.capture_result.set_text(self.tr("cap_encryption_phrase_required"))
                    return
                params["decrypt_passphrase"] = True
            if parent_path:
                params["parent_path"] = parent_path
            repository_index = self.capture_repository.get_selected()
            if repository_index < len(getattr(self, "capture_repositories", [])):
                selected_repository = self.capture_repositories[repository_index]
                if selected_repository.get("id"):
                    params["repository_id"] = selected_repository["id"]
            self.capture_start.set_sensitive(False)
            self.capture_result.set_text(self.tr("cap_requesting_btrfs_receive"))
            self._submit_capture_operation("receive_btrfs_subvolume", params, passphrase=capture_passphrase if self.capture_passphrase_toggle.get_active() else "")
            return
        if operation_id == "capture_btrfs_subvolume":
            source_path = self.capture_btrfs_source.get_text().strip()
            parent_path = self.capture_btrfs_parent.get_text().strip()
            import re
            if not source_path.startswith("/") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
                self.capture_result.set_text(self.tr("cap_btrfs_receive_required"))
                return
            if parent_path and not parent_path.startswith("/") :
                self.capture_result.set_text(self.tr("cap_incremental_parent_absolute"))
                return
            passphrase_encryption = self.capture_passphrase_toggle.get_active()
            params = {"source_path": source_path, "image_id": image_id, "compression": ("zstd", "lz4", "gzip", "xz", "none")[self.capture_compression.get_selected()], "encrypt": passphrase_encryption}
            if passphrase_encryption:
                capture_passphrase = self.capture_passphrase.get_text()
                if not capture_passphrase:
                    self.capture_result.set_text(self.tr("cap_encryption_phrase_required"))
                    return
            if parent_path:
                params["parent_path"] = parent_path
            repository_index = self.capture_repository.get_selected()
            if repository_index < len(getattr(self, "capture_repositories", [])):
                selected_repository = self.capture_repositories[repository_index]
                if selected_repository.get("id"):
                    params["repository_id"] = selected_repository["id"]
            self.capture_start.set_sensitive(False)
            self.capture_result.set_text(self.tr("cap_requesting_btrfs_capture"))
            self._submit_capture_operation("capture_btrfs_subvolume", params, passphrase=capture_passphrase if passphrase_encryption else "")
            return
        if index >= len(getattr(self, "capture_devices", [])):
            self.capture_result.set_text(self.tr("cap_source_disk_required"))
            return
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", image_id):
            self.capture_result.set_text(self.tr("cap_invalid_identifier"))
            return
        qcow2 = self._selected_capture_operation_id() == "capture_disk" and self.capture_format.get_selected() == 0
        compression = ("zstd", "lz4", "gzip", "xz", "none")[self.capture_compression.get_selected()]
        operation_id = self._selected_capture_operation_id()
        if operation_id == "capture_disk":
            passphrase_encryption = self.capture_passphrase_toggle.get_active()
            params = {
                "source": self.capture_devices[index]["path"], "image_id": image_id,
                "image_format": "qcow2" if qcow2 else "bundle",
                "compression": "none" if qcow2 else compression,
                "encrypt": passphrase_encryption,
            }
            action = "capture_disk"
        elif operation_id == "capture_partition":
            passphrase_encryption = self.capture_passphrase_toggle.get_active()
            params = {
                "source": self.capture_devices[index]["path"], "image_id": image_id,
                "partition_id": image_id,
                "compression": compression,
                "encrypt": passphrase_encryption,
            }
            action = "capture_partition"
        elif operation_id == "capture_logical_volume":
            passphrase_encryption = self.capture_passphrase_toggle.get_active()
            params = {"source": self.capture_devices[index]["path"], "image_id": image_id, "compression": compression, "encrypt": passphrase_encryption}
            action = "capture_logical_volume"
        else:
            passphrase_encryption = self.capture_passphrase_toggle.get_active()
            params = {"source": self.capture_devices[index]["path"], "image_id": image_id, "compression": compression, "encrypt": passphrase_encryption}
            action = "capture_stratis_filesystem"
        repository_index = self.capture_repository.get_selected()
        if repository_index < len(getattr(self, "capture_repositories", [])):
            selected_repository = self.capture_repositories[repository_index]
            if selected_repository.get("id"):
                params["repository_id"] = selected_repository["id"]
        if operation_id in {"capture_disk", "capture_partition", "capture_logical_volume", "capture_stratis_filesystem", "restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem"} and self.capture_passphrase_toggle.get_active():
            capture_passphrase = self.capture_passphrase.get_text()
            if not capture_passphrase:
                self.capture_result.set_text(self.tr("cap_encryption_phrase_required"))
                return
            params["encrypt_passphrase" if operation_id in {"capture_disk", "capture_partition", "capture_logical_volume", "capture_stratis_filesystem"} else "decrypt_passphrase"] = True
        self.capture_start.set_sensitive(False)
        self.capture_result.set_text(self.tr("cap_requesting_capture"))
        self._submit_capture_operation(action, params, passphrase=capture_passphrase)

    def _submit_capture_operation(self, action: str, params: dict[str, Any], passphrase: str = "") -> None:
        try:
            plan = build_operation_plan(action, params)
        except OperationPlanError as exc:
            self.capture_start.set_sensitive(True)
            self.capture_result.set_text(self.tr("cap_operation_failed_prefix") + str(exc))
            return
        self._capture_request_generation = getattr(self, "_capture_request_generation", 0) + 1
        request_generation = self._capture_request_generation
        page_generation = self._capture_page_generation
        self.api.submit(
            plan.operation_id,
            dict(plan.parameters),
            on_success=lambda result: self._capture_accepted(
                result, page_generation, request_generation, passphrase
            ),
            on_error=lambda error: self._capture_failed(error, page_generation, request_generation),
        )

    def _capture_view_is_current(self, page_generation: int, operation_id: str | None = None) -> bool:
        if page_generation != self._page_generation or page_generation != getattr(self, "_capture_page_generation", None):
            return False
        if operation_id is not None and getattr(self, "active_capture_id", None) != operation_id:
            return False
        return hasattr(self, "capture_result") and hasattr(self, "capture_start")

    def _capture_accepted(
        self, result: dict[str, Any], page_generation: int | None = None,
        request_generation: int | None = None, passphrase: str = "",
    ) -> None:
        operation_id = result.get("operation_id")
        if not isinstance(operation_id, str) or not operation_id:
            self._capture_failed(
                RuntimeError(self.tr("operation_id_missing")),
                page_generation, request_generation,
            )
            return
        self._local_operation_results = getattr(self, "_local_operation_results", {})
        self._local_operation_results[operation_id] = {"accepted": result, "status": None}
        request_is_latest = request_generation is None or request_generation == getattr(self, "_capture_request_generation", None)
        if request_is_latest:
            self.active_capture_id = operation_id
        if passphrase:
            self.api.submit(
                "provide_capture_passphrase",
                {"operation_id": operation_id, "passphrase": passphrase},
                on_success=lambda _response: self._capture_passphrase_delivered(
                    operation_id, page_generation
                ),
                on_error=lambda error: self._capture_passphrase_failed(
                    error, operation_id, page_generation
                ),
            )
        if request_is_latest and page_generation is not None and self._capture_view_is_current(page_generation):
            self.capture_passphrase.set_text("") if hasattr(self, "capture_passphrase") else None
            self.capture_cancel.set_sensitive(True)
            self.capture_result.set_text(self.tr("cap_operation_accepted_prefix") + operation_id)
            self.capture_progress.set_fraction(0.0)
            self._poll_capture_status(operation_id, page_generation)

    def _capture_passphrase_delivered(self, operation_id: str, page_generation: int | None) -> None:
        if page_generation is not None and self._capture_view_is_current(page_generation, operation_id):
            self.capture_result.set_text(self.tr("cap_age_phrase_delivered"))

    def _capture_passphrase_failed(
        self, error: Exception, operation_id: str | None = None,
        page_generation: int | None = None,
    ) -> None:
        self._capture_action_errors = getattr(self, "_capture_action_errors", {})
        if operation_id:
            self._capture_action_errors[operation_id] = str(error)
            self.api.submit(
                "cancel_local_operation",
                {"operation_id": operation_id},
                on_success=lambda _result: None,
                on_error=lambda cancel_error: self._capture_action_errors.__setitem__(
                    operation_id, str(cancel_error)
                ),
            )
        if page_generation is not None and operation_id and self._capture_view_is_current(page_generation, operation_id):
            self.capture_result.set_text(self.tr("cap_age_delivery_failed_prefix") + str(error))

    def _poll_capture_status(self, operation_id: str | None = None, page_generation: int | None = None) -> bool:
        operation_id = operation_id or getattr(self, "active_capture_id", None)
        page_generation = page_generation if page_generation is not None else getattr(self, "_capture_page_generation", None)
        if not operation_id:
            return GLib.SOURCE_REMOVE
        self.api.submit(
            "local_operation_status",
            {"operation_id": operation_id},
            on_success=lambda status: self._show_capture_status(status, operation_id, page_generation),
            on_error=lambda error: self._capture_status_failed(error, operation_id, page_generation),
        )
        return GLib.SOURCE_REMOVE

    def _show_capture_status(
        self, status: dict[str, Any], operation_id: str | None = None,
        page_generation: int | None = None,
    ) -> None:
        operation_id = operation_id or status.get("operation_id") or getattr(self, "active_capture_id", None)
        if not isinstance(operation_id, str) or not operation_id:
            return
        self._local_operation_results = getattr(self, "_local_operation_results", {})
        if status.get("operation_id") not in (None, operation_id):
            message = self.tr("capture_status_wrong_operation")
            self._capture_action_errors = getattr(self, "_capture_action_errors", {})
            self._capture_action_errors[operation_id] = message
            if page_generation is not None and self._capture_view_is_current(page_generation, operation_id):
                self.capture_result.set_text(message)
                GLib.timeout_add_seconds(5, lambda: self._poll_capture_status(operation_id, page_generation))
            return
        self._local_operation_results.setdefault(operation_id, {})["status"] = status
        if page_generation is None or not self._capture_view_is_current(page_generation, operation_id):
            return
        events = status.get("events") or []
        event = next((e for e in reversed(events) if e.get("state") == "progress"), None)
        details = event.get("details", {}) if event else {}
        total, done = details.get("bytes_total"), details.get("bytes_done", 0)
        if isinstance(total, int) and total > 0 and isinstance(done, int):
            fraction = max(0.0, min(1.0, done / total))
            self.capture_progress.set_fraction(fraction)
            self.capture_progress.set_text(str(round(fraction * 100, 1)) + "%")
        state = status.get("state", "unknown")
        self.capture_result.set_text(self.tr("cap_operation_status_prefix") + operation_id + ": " + str(state))
        if state in {"completed", "failed", "cancelled", "interrupted"}:
            terminal = events[-1].get("details", {}) if events else {}
            detail = terminal.get("error") or terminal.get("reason") or terminal
            self.capture_result.set_text(self.tr("cap_operation_terminal_prefix") + str(state) + ": " + str(detail))
            self.capture_start.set_sensitive(True)
            self.capture_cancel.set_sensitive(False)
            self.active_capture_id = None
            if state == "completed":
                self.api.submit(
                    "inventory",
                    on_success=lambda response: self._populate_capture_devices(response)
                    if self._capture_view_is_current(page_generation) else None,
                    on_error=lambda error: self._capture_failed(error, page_generation)
                    if self._capture_view_is_current(page_generation) else None,
                )
                self._capture_repository_changed(self.capture_repository, None)
            return
        GLib.timeout_add_seconds(2, lambda: self._poll_capture_status(operation_id, page_generation))

    def _capture_status_failed(
        self, error: Exception, operation_id: str | None = None,
        page_generation: int | None = None,
    ) -> None:
        if operation_id:
            self._capture_action_errors = getattr(self, "_capture_action_errors", {})
            self._capture_action_errors[operation_id] = "status: " + str(error)
        if operation_id and page_generation is not None and self._capture_view_is_current(page_generation, operation_id):
            self.capture_result.set_text(self.tr("cap_progress_query_failed_prefix") + str(error))
            self.capture_cancel.set_sensitive(True)
            GLib.timeout_add_seconds(5, lambda: self._poll_capture_status(operation_id, page_generation))

    def _cancel_disk_capture(self, _button: Gtk.Button) -> None:
        operation_id = getattr(self, "active_capture_id", None)
        page_generation = self._capture_page_generation
        if not operation_id:
            return
        self.capture_cancel.set_sensitive(False)
        self.capture_result.set_text(self.tr("cap_cancel_requested_warning"))
        self.api.submit(
            "cancel_local_operation",
            {"operation_id": operation_id},
            on_success=lambda _result: None,
            on_error=lambda error: self._capture_failed(error, page_generation, operation_id=operation_id),
        )

    def _capture_failed(
        self, error: Exception, page_generation: int | None = None,
        request_generation: int | None = None, operation_id: str | None = None,
    ) -> None:
        self._capture_action_errors = getattr(self, "_capture_action_errors", {})
        key = operation_id or (f"request:{request_generation}" if request_generation is not None else "latest")
        self._capture_action_errors[key] = str(error)
        if page_generation is None:
            page_generation = getattr(self, "_capture_page_generation", None)
        if page_generation is None or not self._capture_view_is_current(page_generation, operation_id):
            return
        if request_generation is not None and request_generation != getattr(self, "_capture_request_generation", None):
            return
        if operation_id is not None:
            self.capture_result.set_text(
                self.tr("cap_cancel_request_failed_prefix") + str(error)
            )
            self.capture_cancel.set_sensitive(True)
            return
        if hasattr(self, "capture_passphrase"):
            self.capture_passphrase.set_text("")
        self.capture_result.set_text(self.tr("cap_operation_failed_prefix") + str(error))
        self.capture_start.set_sensitive(True)
        self.capture_cancel.set_sensitive(False)

    def _flatten_devices(devices: Any) -> list[dict[str, Any]]:
        if not isinstance(devices, list):
            return []
        flattened: list[dict[str, Any]] = []
        for device in devices:
            if not isinstance(device, dict):
                continue
            flattened.append(device)
            flattened.extend(FecloraGTK._flatten_devices(device.get("children")))
        return flattened

def main() -> None:
    if not os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("Feclora GTK requires a native Wayland session (WAYLAND_DISPLAY missing)")
    app = Adw.Application(application_id="org.feclora.Appliance")
    frontend: FecloraGTK | None = None

    def activate(application: Adw.Application) -> None:
        nonlocal frontend
        if frontend is None:
            frontend = FecloraGTK(application)

    app.connect("activate", activate)

    def shutdown(_application: Gtk.Application) -> None:
        if frontend is not None:
            frontend._cleanup_pending_image_downloads()
            frontend.api.close()

    app.connect("shutdown", shutdown)
    app.run(None)


if __name__ == "__main__":
    main()
