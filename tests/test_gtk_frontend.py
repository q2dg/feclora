from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class GTKFrontendStructureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path("feclora/gui_gtk.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.methods = {
            node.name: node
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }

    def test_history_and_system_pages_use_translation_catalog(self):
        history = ast.get_source_segment(self.source, self.methods["_history_page"])
        refresh_history = ast.get_source_segment(self.source, self.methods["_refresh_history"])
        show_history = ast.get_source_segment(self.source, self.methods["_show_history_rows"])
        history_failed = ast.get_source_segment(self.source, self.methods["_history_failed"])
        system = ast.get_source_segment(self.source, self.methods["_show_system_page"])
        for key in ("history_query", "querying_records", "status", "refresh", "refresh_history",
                    "inspection_errors", "inspection_hold", "affected_records"):
            self.assertIn(f'self.tr("{key}")', history)
        self.assertIn('self.tr("querying")', refresh_history)
        for key in ("readable_records", "inspection_errors_count", "records"):
            self.assertIn(f"self.tr('{key}')", show_history)
        self.assertIn('self.tr("history_query_failed")', history_failed)
        for key in ("system_description", "system_status", "system_read_only", "querying_system",
                    "system_summary", "host_platform_services_certificates", "refresh",
                    "refresh_status", "query_current_status", "system_details",
                    "system_details_description"):
            self.assertIn(f'self.tr("{key}")', system)

    def test_history_and_system_catalog_entries_cover_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "history_query", "querying_records", "status", "refresh", "refresh_history",
            "inspection_errors", "inspection_hold", "affected_records", "querying",
            "readable_records", "inspection_errors_count", "records", "history_query_failed",
            "system_description", "system_status", "system_read_only", "querying_system",
            "system_summary", "host_platform_services_certificates", "refresh_status",
            "query_current_status", "system_details", "system_details_description",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_frontend_loads_compiled_gettext_catalogs_with_dictionary_fallback(self):
        self.assertIn("import gettext", self.source)
        self.assertIn('locale_dir = Path(__file__).resolve().parent / "locale"', self.source)
        self.assertIn('"feclora", localedir=str(locale_dir), languages=[code], fallback=True', self.source)
        translate = ast.get_source_segment(self.source, self.methods["tr"])
        self.assertIn('self._gettext.gettext(key)', translate)
        self.assertIn('MESSAGES.get(self.language, MESSAGES["en"])', translate)
        changed = ast.get_source_segment(self.source, self.methods["_language_changed"])
        self.assertIn("self._gettext = self._load_gettext(self.language)", changed)

    def test_language_selection_is_session_only_and_not_persisted(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        self.assertIn('self.language = session_preferences.get("language", "en")', init)
        self.assertIn('Path("/run/feclora/session.json")', self.source)
        self.assertNotIn("_load_language", self.source)
        self.assertNotIn("_save_language", self.source)
        self.assertNotIn("_language_path", self.source)
        continue_method = ast.get_source_segment(self.source, self.methods["_continue"])
        self.assertNotIn("write_text", continue_method)
        self.assertNotIn("save_language", continue_method)

    def test_destructive_review_messages_are_translated_in_all_25_locales(self):
        from feclora.ui_catalog import LANGUAGES

        keys = (
            "cap_operation_review_cancelled", "cap_review_operation",
            "cap_review_source", "cap_review_image", "cap_review_destinations",
            "cap_review_overwrite", "cap_review_destination",
            "cap_review_warning", "cap_review_confirmation",
        )
        for _label, language in LANGUAGES:
            content = (ROOT / "po" / f"{language}.po").read_text(encoding="utf-8")
            for key in keys:
                with self.subTest(language=language, key=key):
                    needle = f'msgid "{key}"\nmsgstr "'
                    self.assertEqual(content.count(needle), 1)
                    translation = content.split(needle, 1)[1].split('"', 1)[0]
                    self.assertTrue(translation.strip())

    def test_frontend_uses_libadwaita_application_shell(self):
        self.assertIn('gi.require_version("Adw", "1")', self.source)
        self.assertIn("Adw.ApplicationWindow(application=application)", self.source)
        self.assertIn("Adw.ToolbarView()", self.source)
        self.assertIn("Adw.HeaderBar()", self.source)
        self.assertIn("Adw.WindowTitle.new(title, subtitle)", self.source)
        self.assertIn("Adw.Clamp()", self.source)
        self.assertIn("Adw.ToastOverlay()", self.source)
        self.assertIn("Adw.Toast.new(message)", self.source)
        self.assertIn('app = Adw.Application(application_id="org.feclora.Appliance")', self.source)
        self.assertNotIn("Gtk.ApplicationWindow(application=application)", self.source)

    def test_navigation_uses_adaptive_libadwaita_split_view(self):
        self.assertIn("Adw.NavigationSplitView()", self.source)
        self.assertIn("Adw.NavigationPage.new(sidebar_scroller, \"Feclora\")", self.source)
        self.assertIn("Adw.NavigationPage.new(content, self.tr(\"overview\"))", self.source)
        self.assertIn("self.navigation_split.set_min_sidebar_width(220)", self.source)
        self.assertIn("self.navigation_split.set_sidebar_width_fraction(0.25)", self.source)
        self.assertIn('self.navigation_split.connect("notify::collapsed"', self.source)
        self.assertIn("self.navigation_split.set_show_content(True)", self.source)
        self.assertIn("self.navigation_split.set_show_content(False)", self.source)
        self.assertIn("self.window_title.set_title(page_title)", self.source)

    def test_navigation_sidebar_uses_activatable_libadwaita_rows(self):
        method = ast.get_source_segment(self.source, self.methods["_show_navigation"])
        self.assertIn('Adw.PreferencesGroup(title=self.tr("sections"))', method)
        self.assertIn("Adw.ActionRow(title=self.tr(PAGE_MESSAGE_KEYS[page_id]))", method)
        self.assertIn('row.connect("activated", self._select_page, page_id)', method)
        self.assertIn("row.set_activatable(True)", method)
        self.assertIn("self.navigation_rows[page_id] = row", method)
        self.assertNotIn("Gtk.Button(label=self.tr(PAGE_MESSAGE_KEYS[page_id]))", method)

    def test_every_catalog_navigation_page_has_a_gtk_route(self):
        catalog = ast.parse(Path("feclora/ui_catalog.py").read_text(encoding="utf-8"))
        pages_node = next(
            node for node in catalog.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "PAGES" for target in node.targets)
        )
        pages = ast.literal_eval(pages_node.value)
        select = ast.get_source_segment(self.source, self.methods["_select_page"])
        for page_id, _label in pages:
            with self.subTest(page_id=page_id):
                self.assertIn(f'page_id == "{page_id}"', select)

    def test_navigation_marks_the_current_page_in_sidebar(self):
        show = ast.get_source_segment(self.source, self.methods["_show_navigation"])
        select = ast.get_source_segment(self.source, self.methods["_select_page"])
        self.assertIn("self.navigation_icons: dict[str, Gtk.Image] = {}", show)
        self.assertIn("self.navigation_icons[page_id] = icon", show)
        self.assertIn('row.set_subtitle(self.tr("current_page") if selected else "")', select)
        self.assertIn('icon.set_from_icon_name("emblem-ok-symbolic" if selected else "go-next-symbolic")', select)
        self.assertIn("for navigation_id, row in self.navigation_rows.items()", select)

    def test_continue_waits_for_saved_keyboard_layout_or_manual_choice(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        changed = ast.get_source_segment(self.source, self.methods["_keyboard_selection_changed"])
        accepted = ast.get_source_segment(self.source, self.methods["_accept_keyboard_layout"])
        self.assertIn("self._keyboard_preferences_loaded = False", init)
        self.assertIn("self.continue_button.set_sensitive(self._keyboard_preferences_loaded or self._keyboard_selection_touched)", welcome)
        self.assertIn("self.continue_button.set_sensitive(True)", changed)
        self.assertIn("self._keyboard_preferences_loaded = True", accepted)
        self.assertIn("self.continue_button.set_sensitive(True)", accepted)

    def test_keyboard_feedback_discloses_that_wayland_is_unchanged(self):
        applied = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        continued = ast.get_source_segment(self.source, self.methods["_welcome_configuration_applied"])
        self.assertIn('self.tr("keyboard_tty_only")', applied)
        self.assertIn('self.tr("wayland_restart_requested")', continued)

    def test_weston_restart_restores_live_language_and_keyboard_from_run(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        self.assertIn('Path("/run/feclora/session.json")', self.source)
        self.assertIn("_read_live_session_preferences()", init)
        self.assertIn('self.language = session_preferences.get("language", "en")', init)
        self.assertIn('self.keyboard_layout = session_preferences.get("layout", "us")', init)
        self.assertIn("info.st_uid != 0", self.source)

    def test_weston_restart_resumes_main_navigation_after_welcome_setup(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        self.assertIn('if {"language", "layout"}.issubset(session_preferences):', init)
        self.assertIn("self._show_navigation()", init)
        self.assertIn("self._show_welcome()", init)
        self.assertLess(init.index("self._show_navigation()"), init.index("self._show_welcome()"))

    def test_initial_keyboard_query_does_not_overwrite_manual_selection(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        changed = ast.get_source_segment(self.source, self.methods["_keyboard_selection_changed"])
        accepted = ast.get_source_segment(self.source, self.methods["_accept_keyboard_layout"])
        self.assertIn("self._keyboard_selection_touched = False", init)
        self.assertIn('connect("notify::selected", self._keyboard_selection_changed)', welcome)
        self.assertIn("self._keyboard_selection_touched = True", changed)
        self.assertIn("if not self._keyboard_selection_touched:", accepted)
        self.assertIn("self._keyboard_layout_loading = True", accepted)
        self.assertIn("finally:", accepted)
        self.assertIn("self._keyboard_layout_loading = False", accepted)

    def test_async_callbacks_are_guarded_against_replaced_views(self):
        apply_method = ast.get_source_segment(self.source, self.methods["_apply_keyboard"])
        applied_method = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        select_method = ast.get_source_segment(self.source, self.methods["_select_page"])
        self.assertIn("welcome_generation = self._welcome_generation", apply_method)
        self.assertIn("welcome_generation != self._welcome_generation", applied_method)
        self.assertIn("self._page_generation = getattr(self, \"_page_generation\", 0) + 1", select_method)
        self.assertIn("page_generation != self._page_generation", self.source)

    def test_frontend_fails_closed_to_native_wayland(self):
        self.assertIn('os.environ["GDK_BACKEND"] = "wayland"', self.source)
        self.assertIn('os.environ["GSK_RENDERER"] = "cairo"', self.source)
        self.assertIn('os.environ["GDK_DISABLE"] = "gl,egl,glx,vulkan,dmabuf"', self.source)
        self.assertIn('os.environ.pop("DISPLAY", None)', self.source)
        self.assertIn('if not os.environ.get("WAYLAND_DISPLAY")', self.source)

    def test_wayland_environment_is_set_and_required_before_gtk_import(self):
        gtk_import = self.source.index("import gi")
        backend = self.source.index('os.environ["GDK_BACKEND"] = "wayland"')
        renderer = self.source.index('os.environ["GSK_RENDERER"] = "cairo"')
        graphics_disable = self.source.index('os.environ["GDK_DISABLE"] = "gl,egl,glx,vulkan,dmabuf"')
        display_cleanup = self.source.index('os.environ.pop("DISPLAY", None)')
        display_guard = self.source.index('if not os.environ.get("WAYLAND_DISPLAY"):')
        self.assertLess(backend, gtk_import)
        self.assertLess(renderer, gtk_import)
        self.assertLess(graphics_disable, gtk_import)
        self.assertLess(display_cleanup, gtk_import)
        self.assertLess(display_guard, gtk_import)
        self.assertIn("raise RuntimeError(", self.source[display_guard:gtk_import])

    def test_import_fails_without_wayland_display_before_loading_gi(self):
        environment = os.environ.copy()
        environment.pop("WAYLAND_DISPLAY", None)
        environment["DISPLAY"] = ":99"
        source_root = str(Path(".").resolve())
        environment["PYTHONPATH"] = source_root + os.pathsep + environment.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-c", "import feclora.gui_gtk"],
            cwd=Path.cwd(), env=environment, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WAYLAND_DISPLAY is unset", result.stderr)
        self.assertNotIn("No module named 'gi'", result.stderr)

    def test_validator_runs_gtk_boot_docs_and_unit_checks(self):
        validator = (ROOT / "build/validate.sh").read_text(encoding="utf-8")
        self.assertIn("bash build/validate-gtk-candidate.sh", validator)
        candidate_validator = (ROOT / "build/validate-gtk-candidate.sh").read_text(encoding="utf-8")
        self.assertIn('grep -Fxq "$package" "$KS"', candidate_validator)
        self.assertIn('weston gtk4 libadwaita python3-gobject python3-cairo', candidate_validator)
        self.assertNotIn("wayland-rpms", candidate_validator)
        self.assertIn('os.environ["GSK_RENDERER"] = "cairo"', self.source)
        self.assertIn("python3 build/check_docs.py", validator)
        build_script = (ROOT / "build/build-iso.sh").read_text(encoding="utf-8")
        self.assertIn('python3 "${ROOT_DIR}/build/compile_translations.py"', build_script)
        self.assertIn("python3 -m unittest discover", validator)
        self.assertIn("feclora/ui_api.py", validator)

    def test_welcome_uses_semantic_libadwaita_preference_groups(self):
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        for title in ('self.tr("language_group_title")', 'self.tr("keyboard_group_title")', 'self.tr("actions")'):
            self.assertIn(title, welcome)
        self.assertEqual(welcome.count("Adw.PreferencesGroup("), 3)
        self.assertIn("Adw.ActionRow(", welcome)
        self.assertIn("self.keyboard_selection", welcome)
        self.assertIn("self.keyboard_dropdown.set_selected(", welcome)
        self.assertIn("set_activatable_widget", welcome)

    def test_welcome_callbacks_do_not_mutate_stale_widgets(self):
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        apply = ast.get_source_segment(self.source, self.methods["_apply_keyboard"])
        applied = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        terminal = ast.get_source_segment(self.source, self.methods["_open_root_terminal"])
        continue_method = ast.get_source_segment(self.source, self.methods["_continue"])
        self.assertIn('self._welcome_generation = getattr(self, "_welcome_generation", 0) + 1', welcome)
        self.assertIn('self._welcome_generation = getattr(self, "_welcome_generation", 0) + 1', continue_method)
        self.assertIn("welcome_generation = self._welcome_generation", apply)
        self.assertIn("_keyboard_layout_applied(layout, welcome_generation)", apply)
        self.assertIn("welcome_generation != self._welcome_generation", applied)
        self.assertIn("self.keyboard_layout = layout", applied)
        self.assertIn("self.toast_overlay.add_toast(", terminal)
        self.assertNotIn("self.status.set_text", terminal)

    def test_continue_configures_weston_before_controlled_restart(self):
        continue_method = ast.get_source_segment(self.source, self.methods["_continue"])
        accepted = ast.get_source_segment(self.source, self.methods["_welcome_configuration_applied"])
        failed = ast.get_source_segment(self.source, self.methods["_welcome_configuration_failed"])
        self.assertIn('"configure_wayland_keyboard"', continue_method)
        self.assertIn('"layout": layout', continue_method)
        self.assertIn('"language": self.language', continue_method)
        self.assertIn("self.continue_button.set_sensitive(False)", continue_method)
        self.assertIn("_welcome_configuration_applied(layout, welcome_generation)", continue_method)
        self.assertIn('self.tr("wayland_restart_requested")', accepted)
        self.assertNotIn("self._show_navigation()", accepted)
        self.assertIn("self.continue_button.set_sensitive(True)", failed)
        self.assertIn("welcome_generation != self._welcome_generation", failed)

    def test_keyboard_layout_selection_is_preserved_after_apply(self):
        apply = ast.get_source_segment(self.source, self.methods["_apply_keyboard"])
        accepted = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        self.assertIn('"set_keyboard_layout"', apply)
        self.assertIn("_keyboard_layout_applied(layout, welcome_generation)", apply)
        self.assertIn("self.keyboard_layout = layout", accepted)
        self.assertIn("self.keyboard_selection = layout", accepted)
        language = ast.get_source_segment(self.source, self.methods["_language_changed"])
        self.assertIn("self.keyboard_selection = KEYBOARD_LAYOUTS[keyboard_index][1]", language)
        self.assertIn("apply_ok", accepted)
    def test_operation_form_displays_contextual_workflow_guidance(self):
        operations_page = ast.get_source_segment(self.source, self.methods["_select_page"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn("self.capture_workflow_hint = Gtk.Label", operations_page)
        self.assertIn("self.capture_workflow_hint.set_wrap(True)", operations_page)
        for key in (
            "cap_guidance_capture_disk", "cap_guidance_capture_partition",
            "cap_guidance_restore", "cap_guidance_clone", "cap_guidance_batch",
            "cap_guidance_p2v", "cap_guidance_recovery", "cap_guidance_other",
        ):
            self.assertIn(key, mode)
        self.assertIn("self.capture_workflow_hint.set_text(self.tr(guidance_key))", mode)

    def test_capture_passphrase_is_not_retained_in_frontend_state(self):
        self.assertNotIn("_capture_requests", self.source)
        accepted = ast.get_source_segment(self.source, self.methods["_capture_accepted"])
        self.assertIn('"provide_capture_passphrase"', accepted)
        self.assertIn('"passphrase": passphrase', accepted)

    def test_restore_and_clone_operations_initialize_optional_capture_secret(self):
        method_node = self.methods["_start_disk_capture"]
        method = ast.get_source_segment(self.source, method_node)
        assignments = [
            statement for statement in method_node.body
            if isinstance(statement, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "capture_passphrase" for target in statement.targets)
        ]
        submit_calls = [
            node for node in ast.walk(method_node)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_submit_capture_operation"
            and any(keyword.arg == "passphrase" for keyword in node.keywords)
        ]
        self.assertEqual(len(assignments), 1, "the optional passphrase should have one operation-wide initialization")
        self.assertTrue(submit_calls, "restore/clone submissions must keep the shared passphrase argument safe")
        self.assertLess(assignments[0].lineno, submit_calls[0].lineno)
        self.assertIn('capture_passphrase = ""', method)
        capture_mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('if operation_id != "capture_disk" or self.capture_format.get_selected() != 0:', capture_mode)
        self.assertIn('self.capture_passphrase.set_text("")', capture_mode)


    def test_capture_completion_refreshes_inventory_and_image_catalog(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        self.assertIn('status.get("operation_id") not in (None, operation_id)', status)
        self.assertIn('message = self.tr("capture_status_wrong_operation")', status)
        self.assertIn("self._capture_action_errors[operation_id] = message", status)
        terminal = status[status.index('if state in {"completed", "failed", "cancelled", "interrupted"}:'):]
        self.assertIn('if state == "completed":', terminal)
        self.assertIn('self.api.submit(\n                    "inventory"', terminal)
        self.assertIn("self._populate_capture_devices(response)", terminal)
        self.assertIn("self._capture_repository_changed(self.capture_repository, None)", terminal)

    def test_overview_uses_real_status_api(self):
        method = ast.get_source_segment(self.source, self.methods["_refresh_status"])
        self.assertIn('"status"', method)
        self.assertIn("_show_status", method)

    def test_inventory_uses_real_inventory_api_and_semantic_hierarchical_rows(self):
        method = ast.get_source_segment(self.source, self.methods["_refresh_inventory"])
        self.assertIn('"inventory"', method)
        flatten = ast.get_source_segment(self.source, self.methods["_flatten_devices"])
        self.assertIn('device.get("children")', flatten)
        render = ast.get_source_segment(self.source, self.methods["_show_inventory"])
        subtitle = ast.get_source_segment(self.source, self.methods["_inventory_device_subtitle"])
        append = ast.get_source_segment(self.source, self.methods["_append_inventory_device"])
        for field in ("type", "size_bytes", "model", "filesystem", "mountpoints"):
            self.assertIn(field, subtitle)
        self.assertIn("Adw.PreferencesGroup(", render)
        self.assertIn("Adw.StatusPage(", render)
        self.assertIn("Adw.ActionRow(", append)
        self.assertIn("device.get(\"children\")", append)
        self.assertIn("self._append_inventory_device(group, child, depth + 1)", append)
        self.assertNotIn("Gtk.Grid(", render)
        self.assertIn("_inventory_refresh_generation", method)
        self.assertIn("page_generation == self._page_generation", method)
        self.assertIn("generation != self._inventory_refresh_generation", render)

    def test_disk_capture_uses_inventory_and_privileged_operation_api(self):
        populate = ast.get_source_segment(self.source, self.methods["_populate_capture_devices"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        poll = ast.get_source_segment(self.source, self.methods["_poll_capture_status"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_disk_capture"])
        self.assertIn('"inventory"', self.source)
        self.assertIn('action = "capture_disk"', start)
        self.assertIn('action = "capture_partition"', start)
        self.assertIn('"local_operation_status"', poll)
        self.assertIn('"cancel_local_operation"', cancel)
        self.assertIn('self._flatten_devices(inventory.get("devices"))', populate)
        self.assertIn('d.get("type") == device_type', mode)
        self.assertIn("image_id", start)
        self.assertIn("image_format", start)
        self.assertIn("compression", start)
        self.assertIn("encrypt", start)
        page_select = ast.get_source_segment(self.source, self.methods["_select_page"])
        repository_change = ast.get_source_segment(self.source, self.methods["_capture_repository_changed"])
        self.assertIn("operations_page_generation = self._page_generation", page_select)
        self.assertIn("operations_page_generation == self._page_generation", page_select)
        self.assertIn("_capture_catalog_generation", repository_change)
        self.assertIn("generation == self._capture_catalog_generation", repository_change)
        self.assertIn('Gtk.StringList.new([self.tr("cap_loading_images")])', repository_change)

    def test_lvm_and_stratis_capture_use_filtered_inventory_devices(self):
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        flatten = ast.get_source_segment(self.source, self.methods["_flatten_logical_volumes"])
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        self.assertIn('"capture_logical_volume"', start)
        self.assertIn('"capture_stratis_filesystem"', start)
        self.assertIn('d.get("type") == "dm"', mode)
        self.assertIn('"xfs"', mode)
        self.assertIn('group.get("status") == "healthy"', flatten)
        self.assertIn('volume.get("snapshot")', flatten)
        self.assertIn('identity_counts.get(identity) != 1', flatten)

    def test_btrfs_capture_uses_absolute_paths_and_incremental_parent(self):
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('"capture_btrfs_subvolume"', start)
        self.assertIn('"receive_btrfs_subvolume"', start)
        self.assertIn("source_path", start)
        self.assertIn("target_directory", start)
        self.assertIn("parent_path", start)
        self.assertIn("startswith(\"/\")", start)
        self.assertIn('operation_id == "capture_btrfs_subvolume"', mode)
        self.assertIn('operation_id == "receive_btrfs_subvolume"', mode)
        self.assertIn('self.tr("cap_btrfs_subvolumes_manual")', mode)

    def test_btrfs_operations_preserve_selected_repository(self):
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        self.assertEqual(start.count('params["repository_id"] = selected_repository["id"]'), 6)
        self.assertIn('"capture_btrfs_subvolume"', start)
        self.assertIn('"receive_btrfs_subvolume"', start)

    def test_remote_job_actions_include_refresh_and_preserve_action_mapping(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        action = ast.get_source_segment(self.source, self.methods["_run_remote_job_action"])
        self.assertIn("self.tr('remote_job_actions')", page)
        self.assertIn('("status", "start", "refresh", "arm", "cancel", "stop", "reconcile")', action)
        self.assertIn('action in {"status", "refresh"}', action)

    def test_pxe_answer_publication_supports_scp_over_sshfs(self):
        page = ast.get_source_segment(self.source, self.methods["_show_server_status_page"])
        publisher = ast.get_source_segment(self.source, self.methods["_publish_pxe_answer"])
        self.assertIn('self.tr("scp_sshfs")', page)
        self.assertIn('("upload", "url", "repository", "scp")[source_index] if source_index < 4', publisher)
        self.assertIn('source in {"repository", "scp"}', publisher)
        self.assertIn('repository.get("provider") != "sshfs"', publisher)
        self.assertIn('"repository_id"', publisher)
        self.assertIn('"source_path"', publisher)

    def test_remote_job_import_supports_scp_over_sshfs(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        importer = ast.get_source_segment(self.source, self.methods["_import_remote_job"])
        self.assertIn("self.tr('remote_job_import_sources')", page)
        self.assertIn('"scp"', importer)
        self.assertIn('("upload", "url", "repository", "scp")[source_index] if source_index < 4', importer)
        self.assertIn('source in {"repository", "scp"}', importer)
        self.assertIn('repository.get("provider") != "sshfs"', importer)
        self.assertIn('"repository_id"', importer)
        self.assertIn('"source_path"', importer)

    def test_operations_repository_selector_supports_local_remote_and_s3(self):
        remote = ast.get_source_segment(self.source, self.methods["_populate_capture_repositories"])
        s3 = ast.get_source_segment(self.source, self.methods["_populate_capture_s3_repositories"])
        finish = ast.get_source_segment(self.source, self.methods["_finish_capture_repository_loading"])
        changed = ast.get_source_segment(self.source, self.methods["_capture_repository_changed"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('item.get("mounted") and item.get("verified")', remote)
        self.assertIn('self._capture_s3_repositories', s3)
        self.assertIn('{"id": None, "_kind": "local"}', finish)
        self.assertIn('{**item, "_kind": "s3"}', finish)
        self.assertIn('"repository_images"', changed)
        self.assertIn('self.capture_repository_label.set_visible(True)', mode)
        self.assertIn('self.tr("cap_image_repository")', self.source)
        self.assertIn('self.capture_repository.connect("notify::selected", self._capture_repository_changed)', self.source)

    def test_ddrescue_recovery_and_finalization_use_privileged_api(self):
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('"recover_disk"', start)
        self.assertIn('"finalize_recovery"', start)
        self.assertIn('"retry_passes"', start)
        self.assertIn('"resume"', start)
        self.assertIn('operation_id == "recover_disk"', mode)
        self.assertIn('operation_id == "finalize_recovery"', mode)

    def test_every_shared_local_operation_has_a_gtk_and_api_implementation(self):
        catalog = ast.parse(Path("feclora/ui_catalog.py").read_text(encoding="utf-8"))
        operations_node = next(
            node for node in catalog.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "OPERATIONS" for target in node.targets)
        )
        operations = ast.literal_eval(operations_node.value)
        self.assertEqual(len(operations), 19)
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        for _label, action in operations:
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', self.source)
                self.assertIn(f'"{action}"', api_source)

    def test_all_migrated_operations_are_exposed_by_api_dispatch(self):
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        dispatch = api_source[api_source.index('    if action in {"capture_disk"'):]
        for action in ("capture_logical_volume", "capture_stratis_filesystem", "capture_btrfs_subvolume", "receive_btrfs_subvolume", "recover_disk", "finalize_recovery", "restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "clone_disk", "clone_disk_batch", "clone_partition", "build_recovery_iso", "build_deployment_bundle", "restore_proportional_disk", "capture_p2v", "execute_restore_profile"):
            self.assertIn('"' + action + '"', dispatch)

    def test_disk_capture_format_is_allowlisted_by_privileged_api(self):
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        self.assertIn('"image_format", "encrypt_passphrase"', api_source)

    def test_disk_capture_status_identity_mismatch_retries_original_operation(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        self.assertIn('status.get("operation_id") not in (None, operation_id)', status)
        self.assertIn('self.tr("capture_status_wrong_operation")', status)
        self.assertIn("self._poll_capture_status(operation_id, page_generation)", status)
        self.assertIn("self._capture_view_is_current(page_generation, operation_id)", status)

    def test_disk_capture_cancel_failure_allows_retry_without_resetting_operation(self):
        failed = ast.get_source_segment(self.source, self.methods["_capture_failed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_disk_capture"])
        self.assertIn("operation_id is not None", failed)
        self.assertIn('self.tr("cap_cancel_request_failed_prefix")', failed)
        self.assertIn("self.capture_cancel.set_sensitive(True)", failed)
        self.assertIn("self.capture_start.set_sensitive(True)", failed)
        self.assertIn("operation_id=operation_id", cancel)

    def test_disk_capture_polls_terminal_states_and_exposes_cancel(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        self.assertIn('"completed"', status)
        self.assertIn('"failed"', status)
        self.assertIn('"cancelled"', status)
        self.assertIn('"interrupted"', status)
        self.assertIn("GLib.timeout_add_seconds", status)
        self.assertIn('self.capture_cancel = Gtk.Button(label=self.tr("cap_request_cancel"))', self.source)
        self.assertIn('self.tr("cap_cancel_active"), self.capture_cancel', self.source)
    def test_image_page_inspects_browses_downloads_and_extracts_partition_images(self):
        self.assertIn('"inspect_image_layout"', self.source)
        self.assertIn('"browse_image"', self.source)
        self.assertIn('"verify_image"', self.source)
        self.assertIn('"extract_partition_image"', self.source)
        self.assertIn("base64.b64decode(encoded, validate=True)", self.source)
        self.assertIn("os.O_EXCL, 0o600", self.source)
        self.assertIn('os.fdopen(file_descriptor, "wb")', self.source)
        self.assertIn("self.image_layout", self.source)
        self.assertIn('"repository_images"', self.source)
        repository_loader = ast.get_source_segment(self.source, self.methods["_refresh_repositories"])
        self.assertIn("_repository_refresh_generation", repository_loader)
        self.assertIn("generation == self._repository_refresh_generation", repository_loader)
        repository_page = ast.get_source_segment(self.source, self.methods["_show_repositories_page"])
        self.assertIn("_repository_page_generation", repository_page)
        self.assertIn('self.image_session_id = result.get("session_id", "")', self.source)
        image_loader = ast.get_source_segment(self.source, self.methods["_load_image_catalog"])
        self.assertIn("_image_catalog_generation", image_loader)
        self.assertIn("generation == self._image_catalog_generation", image_loader)
        image_page = ast.get_source_segment(self.source, self.methods["_show_images_page"])
        self.assertIn("_image_page_generation", image_page)
        self.assertIn("self.image_catalog = []", image_page)
        self.assertIn("self.image_layout = None", image_page)
        self.assertIn("self.image_catalog = []", image_loader)
        self.assertIn('Gtk.StringList.new([self.tr("image_loading_images")])', image_loader)
        inspect = ast.get_source_segment(self.source, self.methods["_inspect_selected_image"])
        self.assertLess(inspect.index("_reset_image_layout()"), inspect.index("self.api.submit("))
        self.assertIn("catalog_generation = self._image_catalog_generation", inspect)
        self.assertIn("_show_image_layout(layout, image_id, repository_id, page_generation, window_generation, catalog_generation, request_generation)", inspect)
        browse = ast.get_source_segment(self.source, self.methods["_browse_selected_image"])
        self.assertIn("_image_browse_generation", browse)
        self.assertIn("catalog_generation == self._image_catalog_generation", browse)
        reset = ast.get_source_segment(self.source, self.methods["_reset_image_layout"])
        self.assertIn("_image_browse_generation", reset)
        partition_changed = ast.get_source_segment(self.source, self.methods["_image_partition_changed"])
        self.assertIn("_image_browse_generation", partition_changed)

    def test_image_browser_has_selectable_directory_and_file_entries(self):
        page = ast.get_source_segment(self.source, self.methods["_show_images_page"])
        render = ast.get_source_segment(self.source, self.methods["_show_image_directory"])
        activate = ast.get_source_segment(self.source, self.methods["_image_entry_activated"])
        self.assertIn("Gtk.ListBox()", page)
        self.assertIn('connect("row-activated", self._image_entry_activated)', page)
        self.assertIn("self.image_entry_list.append(row)", render)
        self.assertIn('if current_path != "/"', render)
        self.assertIn('parent_row.set_name("directory|" + parent_path)', render)
        self.assertIn("self.image_entry_list.append(parent_row)", render)
        self.assertIn('kind not in {"directory", "file"}', render)
        self.assertIn('self.image_browse_path.set_text(path)', activate)
        self.assertIn('self.image_download_path.set_text(path)', activate)
        self.assertIn('self._browse_selected_image(None)', activate)
        self.assertIn('self.tr("image_file_selected")', activate)

    def test_proportional_restore_requires_smaller_target_and_kernel_identities(self):
        self.assertIn('self.tr("cap_proportional_restore")', self.source)
        self.assertIn('"restore_proportional_disk"', self.source)
        self.assertIn('source_device.get("major_minor")', self.source)
        self.assertIn('target_device.get("major_minor")', self.source)
        self.assertIn('target_device["size_bytes"] >= source_device["size_bytes"]', self.source)

    def test_remote_job_selector_backing_rows_exclude_missing_identifiers(self):
        method = ast.get_source_segment(self.source, self.methods["_populate_remote_job_controls"])
        self.assertIn('isinstance(item.get("job_id"), str)', method)
        self.assertIn('item.get("job_id").strip()', method)
        self.assertIn('for item in self._remote_jobs', method)
        self.assertNotIn('if item.get("job_id")', method)

    def test_system_page_restores_gtk_configuration_service_and_certificate_details(self):
        page = ast.get_source_segment(self.source, self.methods["_show_system_page"])
        status = ast.get_source_segment(self.source, self.methods["_show_status"])
        self.assertIn("self.system_details_group = Adw.PreferencesGroup(", page)
        self.assertIn('status.get("server_configured")', status)
        self.assertIn('status.get("client_configured")', status)
        self.assertIn('status.get("services")', status)
        self.assertIn('status.get("certificate_status")', status)
        self.assertIn('Adw.ActionRow(title=name, subtitle=value)', status)

    def test_system_and_server_pages_render_service_certificate_and_pxe_status(self):
        self.assertIn('"pxe_service_status"', self.source)
        self.assertIn('"network_interfaces"', self.source)
        self.assertIn('status.get("certificate_status")', self.source)
        self.assertIn('def _show_system_page', self.source)
        self.assertIn('def _show_server_status_page', self.source)
        server_refresh = ast.get_source_segment(self.source, self.methods["_refresh_server_status"])
        server_part = ast.get_source_segment(self.source, self.methods["_server_status_part"])
        server_error = ast.get_source_segment(self.source, self.methods["_server_status_failed"])
        self.assertIn("_server_status_refresh_generation", server_refresh)
        self.assertIn("page_generation == self._server_status_page_generation", server_refresh)
        self.assertIn("generation != self._server_status_refresh_generation", server_part)
        self.assertIn("generation != self._server_status_refresh_generation", server_error)
        selected_server = ast.get_source_segment(self.source, self.methods["_selected_server_interface"])
        server_part = ast.get_source_segment(self.source, self.methods["_server_status_part"])
        self.assertIn("selected == 0", selected_server)
        self.assertIn("interfaces[selected - 1]", selected_server)
        self.assertIn('self.tr("server_select_active_interface")', server_part)

    def test_repository_page_lists_remote_and_s3_storage_state(self):
        self.assertIn('"remote_repositories"', self.source)
        self.assertIn('"s3_repositories"', self.source)
        self.assertIn('item.get("mounted")', self.source)
        self.assertIn('item.get("verified")', self.source)
        self.assertIn('item.get("read_only")', self.source)
        render = ast.get_source_segment(self.source, self.methods["_render_repositories"])
        self.assertIn("previous_key", render)
        self.assertIn("selected_index = next(", render)
        self.assertIn("self.repository_management.set_selected(selected_index)", render)
        repository_loader = ast.get_source_segment(self.source, self.methods["_refresh_repositories"])
        self.assertIn('self._repository_refresh_pending_parts = {"remote", "s3"}', repository_loader)
        self.assertIn('_populate_remote_repositories(response, refresh_generation=generation)', repository_loader)
        self.assertIn('_populate_s3_repositories(response, refresh_generation=generation)', repository_loader)
        remote_loaded = ast.get_source_segment(self.source, self.methods["_populate_remote_repositories"])
        s3_loaded = ast.get_source_segment(self.source, self.methods["_populate_s3_repositories"])
        self.assertIn('self._repository_refresh_part_loaded("remote", refresh_generation)', remote_loaded)
        self.assertIn('self._repository_refresh_part_loaded("s3", refresh_generation)', s3_loaded)
        loaded = ast.get_source_segment(self.source, self.methods["_repository_refresh_part_loaded"])
        self.assertIn("if not pending", loaded)
        self.assertIn("self._render_repositories()", loaded)

    def test_repository_and_p2v_actions_are_page_and_request_scoped(self):
        page = ast.get_source_segment(self.source, self.methods["_show_repositories_page"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_repositories"])
        submit = ast.get_source_segment(self.source, self.methods["_submit_repository_action"])
        done = ast.get_source_segment(self.source, self.methods["_repository_action_done"])
        failed = ast.get_source_segment(self.source, self.methods["_repository_action_failed"])
        p2v_submit = ast.get_source_segment(self.source, self.methods["_submit_p2v_operation"])
        p2v_done = ast.get_source_segment(self.source, self.methods["_p2v_operation_accepted"])
        self.assertIn("self._repository_window_page_generation = self._page_generation", page)
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("request_generation = self._repository_action_generation", submit)
        self.assertIn("self._repository_action_results.append(response)", done)
        self.assertIn("request_generation != self._repository_action_generation", failed)
        self.assertIn("request_generation = self._p2v_action_generation", p2v_submit)
        self.assertIn("self._p2v_operation_results[operation_id] = result", p2v_done)
        self.assertIn("window_generation != self._page_generation", p2v_done)

    def test_image_verification_download_and_extraction_callbacks_keep_identity(self):
        verify = ast.get_source_segment(self.source, self.methods["_verify_selected_image"])
        verified = ast.get_source_segment(self.source, self.methods["_show_image_verification"])
        inspect = ast.get_source_segment(self.source, self.methods["_inspect_selected_image"])
        inspected = ast.get_source_segment(self.source, self.methods["_show_image_layout"])
        download = ast.get_source_segment(self.source, self.methods["_save_image_download"])
        extract = ast.get_source_segment(self.source, self.methods["_extract_selected_partition"])
        accepted = ast.get_source_segment(self.source, self.methods["_image_extraction_accepted"])
        poll = ast.get_source_segment(self.source, self.methods["_poll_image_extraction"])
        status = ast.get_source_segment(self.source, self.methods["_show_image_extraction_status"])
        page = ast.get_source_segment(self.source, self.methods["_show_images_page"])
        self.assertIn("request_generation = self._image_verification_generation", verify)
        self.assertIn("self._image_verification_results[(repository_id, image_id)] = result", verified)
        self.assertIn("request_generation = self._image_inspection_generation", inspect)
        self.assertIn("self._image_inspection_results[(repository_id, image_id)] = layout", inspected)
        self.assertIn("self._image_repository_id() != repository_id", inspected)
        self.assertIn("self._image_download_results.append(str(destination))", download)
        self.assertIn("download_generation == self._image_download_generation", self.source)
        self.assertIn("request_generation = self._image_action_generation", extract)
        self.assertIn('self._image_operation_results[operation_id] = {"accepted": result, "status": None}', accepted)
        self.assertIn('{"operation_id": operation_id}', poll)
        self.assertIn('self._image_operation_results.setdefault(operation_id, {})["status"] = status', status)
        self.assertIn("_poll_image_extraction(pending_operation_id, page_generation, window_generation)", page)
        self.assertIn("not self._image_view_is_current(page_generation, window_generation)", status)

    def test_p2v_operations_are_polled_to_terminal_state_and_resumed(self):
        page = ast.get_source_segment(self.source, self.methods["_show_repositories_page"])
        accepted = ast.get_source_segment(self.source, self.methods["_p2v_operation_accepted"])
        poll = ast.get_source_segment(self.source, self.methods["_poll_p2v_operation"])
        loaded = ast.get_source_segment(self.source, self.methods["_p2v_operation_status_loaded"])
        failed = ast.get_source_segment(self.source, self.methods["_p2v_operation_status_failed"])
        self.assertIn("_latest_p2v_operation_id", page)
        self.assertIn("_poll_p2v_operation(", page)
        self.assertIn("self._latest_p2v_operation_id = operation_id", accepted)
        self.assertLess(accepted.index("self._latest_p2v_operation_id = operation_id"), accepted.index("if page_generation != self._repository_page_generation"))
        self.assertIn('"local_operation_status", {"operation_id": operation_id}', poll)
        self.assertIn('self._p2v_operation_results.setdefault(operation_id, {})["status"] = status', loaded)
        self.assertIn('{"completed", "failed", "cancelled", "interrupted"}', loaded)
        self.assertIn('if state == "completed":\n                self._refresh_repositories(None)', loaded)
        self.assertIn("self._p2v_view_is_current(page_generation, window_generation, operation_id)", loaded)
        self.assertIn("self._p2v_operation_errors[operation_id] = \"status: \" + str(error)", failed)

    def test_image_browse_failure_invalidates_session_without_failing_catalog(self):
        browse = ast.get_source_segment(self.source, self.methods["_browse_selected_image"])
        failed = ast.get_source_segment(self.source, self.methods["_image_browse_failed"])
        self.assertIn("self._image_browse_failed(error, page_generation, window_generation, catalog_generation, browse_generation)", browse)
        self.assertIn('self.image_session_id = ""', failed)
        self.assertIn('self.image_listing.set_text("")', failed)
        self.assertIn("browse_generation != self._image_browse_generation", failed)
        self.assertNotIn("image_catalog_stack.set_visible_child_name", failed)

    def test_image_download_errors_and_feedback_are_bound_to_exact_selection(self):
        download = ast.get_source_segment(self.source, self.methods["_download_selected_image_file"])
        failed = ast.get_source_segment(self.source, self.methods["_image_download_failed"])
        saved = ast.get_source_segment(self.source, self.methods["_save_image_download"])
        current = ast.get_source_segment(self.source, self.methods["_image_download_is_current"])
        self.assertIn("image_id = (self._selected_image() or {}).get(\"image_id\")", download)
        self.assertIn("repository_id = self._image_repository_id()", download)
        self.assertIn("self._image_download_failed(error", download)
        self.assertIn("self._image_download_is_current(", failed)
        self.assertIn("self._image_download_is_current(", saved)
        self.assertIn("self._image_repository_id() == repository_id", current)
        self.assertIn("(self._selected_image() or {}).get(\"image_id\") == image_id", current)

    def test_remote_jobs_uses_three_stage_review_before_job_creation(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        step = ast.get_source_segment(self.source, self.methods["_set_remote_job_wizard_step"])
        advance = ast.get_source_segment(self.source, self.methods["_advance_remote_job_wizard"])
        review = ast.get_source_segment(self.source, self.methods["_refresh_remote_job_review"])
        payload = ast.get_source_segment(self.source, self.methods["_remote_job_form_payload"])
        create = ast.get_source_segment(self.source, self.methods["_create_remote_job_from_form"])
        for key in ("remote_job_wizard_step1", "remote_job_wizard_step2", "remote_job_wizard_review",
                    "remote_job_wizard_back", "remote_job_wizard_next"):
            self.assertIn(f'self.tr("{key}")', page)
        self.assertIn("self.remote_job_wizard_groups[field_stage[name]].add(row)", page)
        self.assertIn("group.set_visible(index == step)", step)
        self.assertIn("self._refresh_remote_job_review()", step)
        self.assertIn("self._remote_job_form_payload(review=True)", advance)
        self.assertIn("or review", payload)
        self.assertIn("self._remote_job_form_payload(review=True)", review)
        self.assertIn("payload[\"authorized_clients\"]", review)
        self.assertIn("interactive local target selection", review)
        self.assertIn("DESTRUCTIVE:", review)
        self.assertIn('self.api.submit(\n            "create_deployment_job", {"job": job}', create)

    def test_remote_jobs_wizard_labels_exist_in_primary_catalogs(self):
        from feclora.ui_catalog import MESSAGES
        keys = {
            "remote_job_wizard_step1", "remote_job_wizard_step2",
            "remote_job_wizard_review", "remote_job_wizard_back",
            "remote_job_wizard_next", "remote_job_wizard_step_counter",
        }
        for language in ("en", "es", "ca"):
            self.assertTrue(keys.issubset(MESSAGES[language]))

    def test_remote_deployment_and_client_history_pages_use_persistent_api(self):
        for action in ('self.api.submit(', '"deployment_jobs"', "self._history_page(self.tr('remote_job_history_description')"):
            self.assertIn(action, self.source)
        self.assertIn('"journals", "journals"', self.source)
        remote_page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        self.assertIn("_remote_jobs_page_generation", remote_page)
        self.assertIn('self._remote_import_pending_parts = {"remote", "s3"}', remote_page)
        remote_loaded = ast.get_source_segment(self.source, self.methods["_remote_import_repository_part_loaded"])
        self.assertIn("if not pending", remote_loaded)
        self.assertIn("self._render_remote_import_repositories()", remote_loaded)
        self.assertIn('details.get("state")', self.source)
        history_page = ast.get_source_segment(self.source, self.methods["_history_page"])
        history_refresh = ast.get_source_segment(self.source, self.methods["_refresh_history"])
        self.assertIn("_history_page_generation", history_page)
        self.assertIn("_history_refresh_generation", history_refresh)
        self.assertIn("page_generation == self._page_generation", history_refresh)
        self.assertIn("generation == self._history_refresh_generation", history_refresh)

    def test_operation_log_and_ddrescue_history_use_persistent_api_records(self):
        self.assertIn('"local_operations"', self.source)
        self.assertIn('"cancel_local_operation"', self.source)
        profile_loader = ast.get_source_segment(self.source, self.methods["_load_restore_profiles_for_repository"])
        self.assertIn("_profile_repository_generation", profile_loader)
        self.assertIn("generation == self._profile_repository_generation", profile_loader)
        self.assertIn('operation_confirmation.get_text() != expected', self.source)
        self.assertIn('"recovery_jobs"', self.source)
        self.assertIn('details.get("destination_may_be_partial")', self.source)
        self.assertIn('item.get("unresolved_bytes")', self.source)
        self.assertIn('item.get("progress_percent")', self.source)
        operation_refresh = ast.get_source_segment(self.source, self.methods["_refresh_operation_log"])
        recovery_refresh = ast.get_source_segment(self.source, self.methods["_refresh_recovery_jobs"])
        self.assertIn("generation == self._operation_log_refresh_generation", operation_refresh)
        self.assertIn("page_generation == self._page_generation", operation_refresh)
        self.assertIn("generation == self._recovery_jobs_refresh_generation", recovery_refresh)
        self.assertIn("page_generation == self._page_generation", recovery_refresh)

    def test_operation_log_displays_each_inspection_error_in_current_page_group(self):
        page = ast.get_source_segment(self.source, self.methods["_show_operation_log_page"])
        render = ast.get_source_segment(self.source, self.methods["_show_operation_log"])
        self.assertIn('self.operation_log_inspection_group = Adw.PreferencesGroup(', page)
        self.assertIn('self.page_body.append(self.operation_log_inspection_group)', page)
        self.assertIn('response.get("inspection_errors")', render)
        self.assertIn('self.operation_log_inspection_group', render)
        self.assertIn('error_group.add(Adw.ActionRow(title=str(path), subtitle=str(reason)))', render)
        self.assertIn('self.tr("oplog_do_not_repeat")', render)

    def test_network_page_uses_active_profiles_and_validated_ipv4_checkpoint(self):
        for action in ('"network_connection_profiles"', '"network_interfaces"', '"apply_network_profile"'):
            self.assertIn(action, self.source)
        self.assertIn('ipaddress.IPv4Address(self.network_address.get_text().strip())', self.source)
        self.assertIn('"rollback_timeout": 120', self.source)
        self.assertIn('interface.get("interface") != profile.get("device")', self.source)
        profiles = ast.get_source_segment(self.source, self.methods["_populate_network_profiles"])
        interfaces = ast.get_source_segment(self.source, self.methods["_update_network_interface_options"])
        apply = ast.get_source_segment(self.source, self.methods["_apply_network_profile"])
        self.assertIn('self.tr("network_select_profile")', profiles)
        self.assertIn('self.tr("network_select_interface")', interfaces)
        self.assertIn("index - 1", interfaces)
        self.assertIn("profile_index == 0", apply)
        self.assertIn("interface_index == 0", apply)
        network_page = ast.get_source_segment(self.source, self.methods["_show_network_page"])
        applied = ast.get_source_segment(self.source, self.methods["_network_applied"])
        self.assertIn("_network_page_generation", network_page)
        self.assertIn("page_generation == self._network_page_generation", network_page)
        self.assertIn("current_generation == self._network_page_generation", applied)
        self.assertIn("self.network_active_profiles = []", network_page)
        self.assertIn("self.network_interfaces = []", network_page)
        self.assertIn("self.network_interface_records = []", applied)
        self.assertIn('Gtk.StringList.new([self.tr("network_profiles_loading")])', applied)

    def test_restore_profiles_are_bound_to_stable_disk_identity_and_single_use_confirmation(self):
        for action in ('"restore_profiles"', '"create_restore_profile"', '"execute_restore_profile"'):
            self.assertIn(action, self.source)
        self.assertIn('item.get("wwn") or item.get("serial")', self.source)
        self.assertIn('"target_wwn": target.get("wwn")', self.source)
        self.assertIn('"target_serial": target.get("serial")', self.source)
        self.assertIn('profile.get("consumed")', self.source)
        self.assertIn('self.profile_confirmation.get_text() != expected', self.source)
        self.assertIn('"cancel_local_operation"', self.source)

    def test_p2v_capture_uses_disk_inventory_and_qcow2_conversion_api(self):
        catalog = Path("feclora/ui_catalog.py").read_text(encoding="utf-8")
        self.assertIn('("Capturar disco virtual QCOW2 (P2V)", "capture_p2v")', catalog)
        self.assertIn('"capture_p2v"', self.source)
        self.assertIn('params = {"source": self.capture_devices[index]["path"], "image_id": image_id}', self.source)

    def test_batch_disk_clone_uses_inventory_selected_targets_and_exact_confirmation(self):
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        hint = ast.get_source_segment(self.source, self.methods["_update_capture_confirmation_hint"])
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        self.assertIn('"clone_disk_batch"', mode)
        self.assertIn('self.capture_batch_targets_row.set_visible(is_batch_clone)', mode)
        self.assertIn('phrase = "CLONE " + source + " TO " + ", ".join(targets)', hint)
        self.assertIn('available_targets = {str(item.get("path"))', start)
        self.assertIn('"targets": targets', start)
        self.assertIn('"clone_disk_batch"', start)

    def test_restore_and_clone_operations_use_inventory_images_and_exact_confirmation(self):
        self.assertIn('"images"', self.source)
        self.assertIn('"restore_disk"', self.source)
        self.assertIn('"restore_partition"', self.source)
        self.assertIn('"restore_logical_volume"', self.source)
        self.assertIn('"restore_stratis_filesystem"', self.source)
        self.assertIn('"clone_disk"', self.source)
        self.assertIn('"clone_partition"', self.source)
        self.assertIn('"build_recovery_iso"', self.source)
        self.assertIn('"build_deployment_bundle"', self.source)
        self.assertIn('target_wwn and not target_serial', self.source)
        self.assertIn('base_iso.lower().endswith(".iso")', self.source)
        self.assertIn('"remote_repositories"', self.source)
        self.assertIn('"repository_images"', self.source)
        self.assertIn('self.capture_repository.connect("notify::selected"', self.source)
        self.assertIn("self.capture_source_label.set_visible(source_visible)", self.source)
        self.assertIn('params["repository_id"] = selected_repository["id"]', self.source)
        self.assertIn('repository.get("mounted")', self.source)
        self.assertIn('repository.get("verified")', self.source)
        self.assertIn('json.loads(job_text)', self.source)
        self.assertIn("capture_bundle_name_label.set_visible(is_bundle)", self.source)
        self.assertIn("capture_deployment_job_label.set_visible(is_bundle)", self.source)
        self.assertIn('confirmation != expected', self.source)
        self.assertIn('image.get("image_type") != expected_type', self.source)

    def test_legacy_p2v_import_and_s3_export_are_available_in_gtk(self):
        self.assertIn('self.tr("repo_legacy_p2v")', self.source)
        self.assertIn('def _import_legacy_p2v', self.source)
        self.assertIn('def _export_legacy_p2v', self.source)
        self.assertIn('self._submit_p2v_operation("import_p2v"', self.source)
        self.assertIn('self._submit_p2v_operation("export_p2v_s3"', self.source)
        self.assertIn('"source_image_id": source_image_id', self.source)
        self.assertIn('"source_repository_id": sources[source_index - 1]["id"]', self.source)
        self.assertIn('params["destination_repository_id"]', self.source)
        self.assertIn('self.p2v_import_repository', self.source)
        self.assertIn('self.p2v_export_repository', self.source)
        self.assertIn('self.p2v_result.set_text', self.source)

    def test_pxe_answer_s3_repository_selector_includes_configured_s3_without_mount_flags(self):
        start = self.source.index("    def _pxe_answer_s3_repositories")
        end = self.source.index("    def _render_pxe_answer_repositories", start)
        method = self.source[start:end]
        self.assertIn('item for item in response.get("repositories", [])', method)
        self.assertIn('isinstance(item, dict) and item.get("id")', method)
        self.assertNotIn('item.get("mounted")', method)
        self.assertNotIn('item.get("verified")', method)
        pxe_loader = ast.get_source_segment(self.source, self.methods["_refresh_pxe_answer_repositories"])
        pxe_loaded = ast.get_source_segment(self.source, self.methods["_pxe_answer_repository_part_loaded"])
        self.assertIn('self._pxe_answer_pending_parts = {"remote", "s3"}', pxe_loader)
        self.assertIn("page_generation == self._server_status_page_generation", pxe_loader)
        self.assertIn("if not pending", pxe_loaded)
        self.assertIn("self._render_pxe_answer_repositories()", pxe_loaded)

    def test_repository_management_and_credential_controls_use_allowlisted_api(self):
        for action in (
            '"check": "check_s3_repository"',
            '"remove": "remove_s3_repository"',
            '"check": "check_remote_repository"',
            '"mount": "mount_remote_repository"',
            '"unmount": "unmount_remote_repository"',
            '"remove": "remove_remote_repository"',
            '"systemd_credentials"',
            'self._submit_repository_action("put_systemd_credential"',
            'self._submit_repository_action("remove_systemd_credential"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('mount_state != "unmounted"', self.source)
        self.assertIn('mount_state != "identity_verified"', self.source)
        self.assertIn('f"REMOVE {identifier}"', self.source)
        self.assertIn('credential_management', self.source)
        self.assertIn('repository_management_rows', self.source)
        self.assertIn('self.tr("repo_definition_loaded")', self.source)
        self.assertIn('self.remote_id.set_editable(False)', self.source)
        self.assertIn('self.s3_id.set_editable(False)', self.source)
        self.assertIn('self.remote_id.set_editable(True)', self.source)
        self.assertIn('self.s3_id.set_editable(True)', self.source)
        self.assertIn('action = "update_remote_repository" if existing else "add_remote_repository"', self.source)
        self.assertIn('action = "update_s3_repository" if existing else "add_s3_repository"', self.source)
        self.assertIn('self.s3_credential = Gtk.DropDown.new_from_strings([self.tr("repo_select_s3_credential")])', self.source)
        self.assertIn('def _populate_s3_credential_selector', self.source)
        self.assertIn('def _selected_s3_credential_id', self.source)
        self.assertIn('credential_id = self._selected_s3_credential_id()', self.source)
        self.assertIn('previous_id = self._selected_s3_credential_id()', self.source)
        self.assertIn('if item.get("id") == previous_id', self.source)
        self.assertIn('previous_path = (', self.source)
        self.assertIn('if item.get("path") == previous_path', self.source)
        self.assertIn('self._submit_repository_action(api_action', self.source)
        self.assertRegex(self.source, r"self\.api\.submit\(\s*action,\s*params")

    def test_server_bootstrap_tls_and_pxe_controls_use_existing_api_contracts(self):
        for action in (
            '"bootstrap_server"',
            '"renew_server_certificate"',
            '"rotate_server_keypair"',
            '"validate_pxe_profile"',
            '"start_pxe_services"',
            '"stop_pxe_services"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('"interface": selected.get("interface")', self.source)
        self.assertIn('"prefix_length": selected.get("prefix_length")', self.source)
        self.assertIn('"RENEW SERVER CERTIFICATE"', self.source)
        self.assertIn('"ROTATE SERVER TLS KEYPAIR"', self.source)
        self.assertIn('"authoritative_confirmed": self.pxe_authoritative.get_active()', self.source)
        self.assertIn('self.pxe_mode.connect("notify::selected", self._pxe_mode_changed)', self.source)
        self.assertIn('def _pxe_mode_changed(self, _widget: Gtk.DropDown', self.source)
        self.assertIn('self.pxe_pool_start_row, self.pxe_pool_end_row', self.source)
        self.assertIn('row.set_visible(isolated)', self.source)
        self.assertIn('self._pxe_profile = None', self.source)
        self.assertIn('self.pxe_start.set_sensitive(False)', self.source)
        self.assertIn('self._pxe_pending_profile = profile', self.source)
        invalidate = ast.get_source_segment(self.source, self.methods["_invalidate_pxe_validation"])
        mode_changed = ast.get_source_segment(self.source, self.methods["_pxe_mode_changed"])
        validate = ast.get_source_segment(self.source, self.methods["_validate_pxe_profile"])
        self.assertIn("_pxe_validation_generation", invalidate)
        self.assertIn("self._pxe_pending_profile = None", invalidate)
        self.assertIn("self._invalidate_pxe_validation()", mode_changed)
        self.assertIn("token=generation", validate)
        self.assertIn("window_generation = self._server_window_page_generation", validate)
        self.assertIn('self.pxe_authoritative.connect("toggled", self._pxe_inputs_changed)', self.source)
        self.assertIn('self.pxe_start.set_sensitive(False)', self.source)

    def test_pxe_answer_publication_revocation_and_age_workflows(self):
        for action in (
            '"publish_pxe_answer"',
            '"revoke_pxe_answer"',
            '"pxe_age_passphrase_status"',
            '"provide_pxe_age_passphrase"',
            '"export_server_age_recipients"',
            '"refresh_client_age_recipients"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('"source": source', self.source)
        self.assertIn('request["answer_base64"] = base64.b64encode(payload).decode("ascii")', self.source)
        self.assertIn('request["repository_id"]', self.source)
        self.assertIn('request["source_path"]', self.source)
        self.assertIn('self.pxe_answer_revoke_id.set_text(job_id)', self.source)
        publisher = ast.get_source_segment(self.source, self.methods["_pxe_answer_published"])
        revoker = ast.get_source_segment(self.source, self.methods["_pxe_answer_revoked"])
        self.assertIn("self._pxe_published_answer = result", publisher)
        self.assertIn("result.get(\"job_id\") or requested_job_id", publisher)
        self.assertIn("self._pxe_published_answer = None", revoker)
        self.assertIn('self.pxe_passphrase.set_visibility(False)', self.source)
        self.assertIn('self.pxe_passphrase.set_text("")', self.source)
        self.assertIn('self.pxe_passphrase.set_sensitive(False)', self.source)

    def test_remote_deployment_definition_import_and_lifecycle_actions(self):
        for action in (
            '"deployment_jobs"',
            '"remote_repositories"',
            '"s3_repositories"',
            '"create_deployment_job"',
            '"import_deployment_job"',
            '"deployment_service_status"',
            '"start_deployment_service"',
            '"arm_deployment_job"',
            '"cancel_deployment_job"',
            '"stop_deployment_service"',
            '"reconcile_deployment_job"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('f"ARM PHYSICAL MULTICAST {job_id}', self.source)
        self.assertIn('f"ARM MULTICAST {job_id}', self.source)
        self.assertIn('f"CANCEL {job_id}"', self.source)
        self.assertIn('f"RECONCILE {job_id}"', self.source)
        self.assertIn('job.get("interrupted") or job.get("job_state") != "created"', self.source)
        self.assertIn('def _stop_remote_job_after_status', self.source)
        self.assertIn('self.remote_job_json.get_buffer().set_text', self.source)

    def test_authenticated_client_inspection_start_and_status_workflows(self):
        for action in (
            '"network_interfaces"',
            '"inventory"',
            '"inspect_remote_job"',
            '"start_client_job"',
            '"client_job_status"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('"network_interface": interface["interface"]', self.source)
        self.assertIn('"source_address": interface["address"]', self.source)
        self.assertIn('f"ERASE {target}"', self.source)
        self.assertIn('else f"READ {target}"', self.source)
        self.assertIn('self.client_confirmation.get_text()', self.source)
        self.assertIn('compression_values = tuple(value for _label, value in CLIENT_JOB_COMPRESSION)', self.source)
        self.assertIn('encryption_allowed = job.get("operation") == "save"', self.source)
        self.assertIn('self.client_encrypt.set_sensitive(encryption_allowed)', self.source)
        self.assertIn('igmp_allowed = job.get("transport") == "multicast" and job.get("operation") in {"restore", "clone"}', self.source)
        self.assertIn('self.client_igmp.set_sensitive(igmp_allowed)', self.source)
        self.assertIn('self.client_igmp.get_active()', self.source)
        self.assertIn('igmp_confirmed = (', self.source)
        self.assertIn('and job.get("operation") in {"restore", "clone"}', self.source)
        self.assertNotIn('antes de iniciar la restauración multicast', self.source)
        self.assertIn('job.get("transport") == "multicast" and job.get("operation") in {"restore", "clone"}', self.source)
        self.assertIn('self._client_logical_volumes', self.source)
        self.assertIn('self._client_eligible_targets', self.source)
        client_page = ast.get_source_segment(self.source, self.methods["_show_client_jobs_page"])
        inspection = ast.get_source_segment(self.source, self.methods["_inspect_client_job"])
        invalidation = ast.get_source_segment(self.source, self.methods["_invalidate_client_inspection"])
        self.assertIn("_client_page_generation", client_page)
        self.assertIn("self.client_server_host.connect(\"changed\", self._client_inputs_changed)", client_page)
        self.assertIn("generation == self._client_inspection_generation", inspection)
        self.assertIn("self._client_remote_inspection = None", invalidation)
        self.assertIn("self.client_target.set_selected(0)", invalidation)
        self.assertIn("self._invalidate_client_inspection()", self.source)

    def test_remote_repository_selector_handles_async_source_completion_order(self):
        self.assertIn('self._remote_import_remote_rows =', self.source)
        self.assertIn('self._remote_import_s3_rows =', self.source)
        self.assertIn('getattr(self, "_remote_import_remote_rows", []) + getattr(self, "_remote_import_s3_rows", [])', self.source)
        self.assertIn('def _update_client_inventory_summary', self.source)

    def test_remote_repository_provider_forms_cover_sshfs_nfs_and_smb(self):
        for token in (
            'Gtk.DropDown.new_from_strings(["SSHFS", "NFS", "SMB/CIFS"])',
            'self._remote_provider_changed(self.remote_provider)',
            'self.remote_identity.set_visible(provider == "sshfs")',
            'self.remote_credential.set_visible(provider == "smb")',
            '"provider": provider',
            '"credential_file": credential_file',
            '"identity_file": identity_file',
            '"known_hosts_file": known_hosts_file',
            'self._selected_remote_credential_path(self.remote_credential, "_remote_smb_credentials")',
        ):
            self.assertIn(token, self.source)
        self.assertIn("self.tr('repo_sshfs_credentials_required')", self.source)
        self.assertIn("self.tr('repo_smb_credentials_required')", self.source)
        self.assertIn('{"sshfs": 0, "nfs": 1, "smb": 2}', self.source)

    def test_server_administration_uses_libadwaita_preferences_groups(self):
        start = self.source.index("    def _show_server_status_page")
        end = self.source.index("\n    def ", start + 10)
        page = self.source[start:end]
        self.assertGreaterEqual(page.count("Adw.PreferencesGroup("), 4)
        for key in (
            "server_status", "server_identity_tls", "pxe_services",
            "unattended_pxe_answers", "age_encryption_recipients",
        ):
            self.assertIn(f'self.tr("{key}")', page)
        self.assertIn("def add_row(group: Adw.PreferencesGroup, title: str, widget: Gtk.Widget)", page)
        self.assertIn("row.add_suffix(widget)", page)
        self.assertIn("row.set_activatable_widget(widget)", page)
        self.assertIn('self.pxe_passphrase.set_visibility(False)', page)
        self.assertIn("self.pxe_start.set_sensitive(False)", page)
        self.assertIn('self._refresh_server_status(None)', page)
        for action in (
            'self._bootstrap_server',
            'self._renew_server_certificate',
            'self._rotate_server_keypair',
            'self._validate_pxe_profile',
            'self._start_pxe_services',
            'self._stop_pxe_services',
            'self._publish_pxe_answer',
            'self._revoke_pxe_answer',
            'self._export_server_age_recipients',
            'self._refresh_client_age_recipients',
            'self._submit_pxe_passphrase',
        ):
            self.assertIn(action, page)

    def test_server_and_pxe_page_labels_use_translation_catalog(self):
        page = ast.get_source_segment(self.source, self.methods["_show_server_status_page"])
        for key in (
            "server_admin_description", "server_status", "server_health", "querying_server",
            "summary", "privileged_api_status", "refresh", "server_identity_tls",
            "server_identity_description", "server_interface", "prepare_tls_identity",
            "renew_confirmation", "renew_certificate", "rotate_confirmation", "rotate_tls_key",
            "pxe_services", "pxe_description", "proxy_dhcp", "isolated_network", "network_mode",
            "dhcp_range_start", "dhcp_range_end", "lease_duration", "ipv4_gateway",
            "dns_server", "http_port", "client_limit", "max_duration",
            "dhcp_authoritative_confirm", "dhcp_authorization", "validate_profile",
            "preflight_no_changes", "start_pxe", "stop_pxe", "pxe_unvalidated",
            "unattended_pxe_answers", "pxe_answers_description", "answer_source",
            "deployment_job", "path_or_url", "publish_validate_pxe", "revoke_pxe_answer",
            "age_encryption_recipients", "age_description", "export_age_recipients",
            "client_inventory", "querying_age_request", "age_passphrase",
            "deliver_passphrase_worker",
        ):
            self.assertIn(f'self.tr("{key}")', page)

    def test_server_and_pxe_catalog_entries_cover_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "server_admin_description", "server_status", "server_health", "querying_server",
            "summary", "privileged_api_status", "refresh", "server_identity_tls",
            "server_identity_description", "server_interface", "prepare_tls_identity",
            "renew_confirmation", "renew_certificate", "rotate_confirmation", "rotate_tls_key",
            "pxe_services", "pxe_description", "proxy_dhcp", "isolated_network", "network_mode",
            "dhcp_range_start", "dhcp_range_end", "lease_duration", "ipv4_gateway",
            "dns_server", "http_port", "client_limit", "max_duration",
            "dhcp_authoritative_confirm", "dhcp_authorization", "validate_profile",
            "preflight_no_changes", "start_pxe", "stop_pxe", "pxe_unvalidated",
            "unattended_pxe_answers", "pxe_answers_description", "answer_source",
            "deployment_job", "path_or_url", "publish_validate_pxe", "revoke_pxe_answer",
            "age_encryption_recipients", "age_description", "export_age_recipients",
            "client_inventory", "querying_age_request", "age_passphrase",
            "deliver_passphrase_worker",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_system_refresh_retries_ignore_stale_results_and_surface_current_errors(self):
        from types import MethodType, SimpleNamespace
        requests = []
        shown = []
        errors = []
        def submit(action, **callbacks):
            requests.append((action, callbacks))
        fake = SimpleNamespace(
            _status_refresh_generation=0, _page_generation=2,
            api=SimpleNamespace(submit=submit),
            tr=lambda key: key,
            status_summary=SimpleNamespace(set_text=lambda value: None),
            _show_status=lambda status, generation, page: shown.append((status, generation, page)),
            _show_error=lambda error: errors.append(str(error)),
        )
        node = self.methods["_refresh_status"]
        namespace = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])), "<gtk-refresh-status>", "exec"), namespace)
        refresh = MethodType(namespace["_refresh_status"], fake)
        refresh(None)
        refresh(None)
        self.assertEqual([action for action, _callbacks in requests], ["status", "status"])
        old_callbacks = requests[0][1]
        new_callbacks = requests[1][1]
        old_callbacks["on_success"]({"hostname": "stale"})
        old_callbacks["on_error"](RuntimeError("stale backend failure"))
        self.assertEqual(shown, [])
        self.assertEqual(errors, [])
        new_callbacks["on_success"]({"hostname": "current"})
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0][0]["hostname"], "current")
        new_callbacks["on_error"](RuntimeError("current backend failure"))
        self.assertEqual(errors, ["current backend failure"])

    def test_history_refresh_discards_callbacks_after_page_replacement(self):
        from types import MethodType, SimpleNamespace
        captured = {}
        def submit(action, **kwargs):
            captured.update(action=action, **kwargs)
        fake = SimpleNamespace(
            _history_refresh_generation=0, _history_page_generation=4,
            _page_generation=4, api=SimpleNamespace(submit=submit),
            history_summary=SimpleNamespace(set_text=lambda value: None),
            tr=lambda key: key,
        )
        node = self.methods["_refresh_history"]
        namespace = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])), "<gtk-refresh-history>", "exec"), namespace)
        callback = MethodType(namespace["_refresh_history"], fake)
        callback("history_action", "records", lambda item: ())
        self.assertEqual(captured["action"], "history_action")
        fake._page_generation = 5
        self.assertIsNone(captured["on_success"]({}))
        self.assertIsNone(captured["on_error"](RuntimeError("stale")))

    def test_system_status_uses_libadwaita_preferences_rows(self):
        start = self.source.index("    def _show_system_page")
        end = self.source.index("    def _show_server_status_page", start)
        page = self.source[start:end]
        self.assertIn("Adw.PreferencesGroup(", page)
        self.assertIn('title=self.tr("system_status")', page)
        self.assertIn('status_row = Adw.ActionRow(title=self.tr("system_summary"))', page)
        self.assertIn("status_row.add_suffix(self.status_summary)", page)
        self.assertIn('refresh_row = Adw.ActionRow(title=self.tr("refresh_status"))', page)
        self.assertIn("refresh_row.set_activatable_widget(refresh)", page)
        self.assertIn("self._refresh_status(None)", page)
        refresh_status = ast.get_source_segment(self.source, self.methods["_refresh_status"])
        show_status = ast.get_source_segment(self.source, self.methods["_show_status"])
        select_page = ast.get_source_segment(self.source, self.methods["_select_page"])
        self.assertIn("_status_refresh_generation", refresh_status)
        self.assertIn("page_generation == self._page_generation", refresh_status)
        self.assertIn("generation != self._status_refresh_generation", show_status)
        self.assertIn("_page_generation", select_page)

    def test_image_catalog_uses_libadwaita_loading_empty_and_error_states(self):
        self.assertIn("self.image_catalog_stack = Gtk.Stack()", self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("image_no_disk_images")', self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("image_loading_catalog")', self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("image_catalog_load_error")', self.source)
        self.assertIn('self.image_catalog_stack.set_visible_child_name("loading")', self.source)
        self.assertIn('self.image_catalog_stack.set_visible_child_name("images" if self.image_catalog else "empty")', self.source)
        self.assertIn('self.image_catalog_stack.set_visible_child_name("error")', self.source)
        self.assertIn('self.image_select.set_model(Gtk.StringList.new(labels or []))', self.source)

    def test_network_configuration_uses_native_libadwaita_controls(self):
        page = ast.get_source_segment(self.source, self.methods["_show_network_page"])
        self.assertIn('Adw.PreferencesGroup(\n            title=self.tr("network_ipv4_group")', page)
        self.assertIn("def add_network_combo(title: str, labels: list[str]) -> Adw.ComboRow:", page)
        self.assertIn("def add_network_entry(title: str) -> Adw.EntryRow:", page)
        self.assertEqual(page.count("add_network_combo("), 4)
        self.assertEqual(page.count("add_network_entry("), 5)
        self.assertNotIn("Gtk.DropDown", page)
        self.assertNotIn("Gtk.Entry", page)
        self.assertIn("self.network_address_row = self.network_address", page)
        self.assertIn("self.network_dns_row = self.network_dns", page)
        self.assertIn("self._network_method_changed(self.network_method, None)", page)
        self.assertIn("for row in (self.network_address_row, self.network_prefix_row, self.network_gateway_row, self.network_dns_row):", self.source)
        self.assertIn("row.set_visible(manual)", self.source)

    def test_operation_and_recovery_histories_use_libadwaita_empty_states(self):
        self.assertIn("self.operation_log_stack = Gtk.Stack()", self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("oplog_empty")', self.source)
        self.assertIn('self.operation_log_stack.set_visible_child_name("records" if operations else "empty")', self.source)
        self.assertIn("self.recovery_jobs_stack = Gtk.Stack()", self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("recovery_empty")', self.source)
        self.assertIn('self.recovery_jobs_stack.set_visible_child_name("jobs" if jobs else "empty")', self.source)
        self.assertIn('self.operation_log_empty.set_title(self.tr("oplog_read_failed_title"))', self.source)
        self.assertIn('self.operation_log_empty.set_title(self.tr("oplog_no_records"))', self.source)
        self.assertIn('self.recovery_jobs_empty.set_title(self.tr("recovery_read_failed"))', self.source)
        self.assertIn('self.recovery_jobs_empty.set_title(self.tr("recovery_empty"))', self.source)

    def test_recovery_jobs_catalog_covers_three_locales(self):
        from feclora.ui_catalog import MESSAGES
        required = {"recovery_description", "recovery_status", "recovery_status_desc",
                    "recovery_querying", "recovery_jobs", "recovery_jobs_desc",
                    "recovery_inspection_errors", "recovery_inspection_desc",
                    "recovery_empty", "recovery_empty_desc", "recovery_reading",
                    "recovery_col_job", "recovery_col_state", "recovery_col_source",
                    "recovery_col_recovered", "recovery_col_pending", "recovery_col_progress",
                    "recovery_summary_count", "recovery_interrupted_hint",
                    "recovery_read_failed", "recovery_read_failed_desc"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_operation_cancel_failure_keeps_history_visible_and_allows_retry(self):
        failure = ast.get_source_segment(self.source, self.methods["_operation_log_failed"])
        self.assertIn("if operation_id is not None:", failure)
        self.assertIn('self.tr("oplog_cancel_retry")', failure)
        self.assertIn("return", failure[failure.index('self.tr("oplog_cancel_retry")'):])
        self.assertIn('self.tr("oplog_cancel_failed")', failure)
        self.assertLess(
            failure.index('self.tr("oplog_cancel_failed")'),
            failure.index('self.operation_log_stack.set_visible_child_name("empty")'),
        )

    def test_operation_log_disables_cancel_for_terminal_and_remote_operations(self):
        page = self.source[self.source.index("    def _show_operation_log_page"):self.source.index("    def _refresh_operation_log")]
        selection = ast.get_source_segment(self.source, self.methods["_operation_cancel_selection_changed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_selected_logged_operation"])
        self.assertIn('notify::selected', page)
        self.assertIn("cancel.set_sensitive(False)", page)
        self.assertIn('operation.get("state") in {"queued", "preflight", "running"}', selection)
        self.assertIn('operation.get("cancellable", True) is not False', selection)
        self.assertIn('operation.get("cancellable", True) is False', cancel)
        self.assertIn('self.tr("oplog_cannot_cancel")', cancel)

    def test_navigation_content_is_scrollable_for_full_operator_forms(self):
        self.assertIn("page_scroller = Gtk.ScrolledWindow()", self.source)
        self.assertIn("page_scroller.set_child(self.page_body)", self.source)

    def test_kiosk_window_is_fullscreen_and_not_decorated_or_closable(self):
        self.assertIn("self.window.fullscreen()", self.source)
        self.assertIn("self.window.set_decorated(False)", self.source)
        self.assertIn('self.window.connect("close-request"', self.source)


    def test_remote_job_and_deployment_histories_use_libadwaita_rows(self):
        start = self.source.index("    def _history_page")
        end = self.source.index("    def _show_remote_jobs_page", start)
        history = self.source[start:end]
        self.assertIn('title=self.tr("history_query")', history)
        self.assertIn('summary_row = Adw.ActionRow(title=self.tr("status")', history)
        self.assertIn('refresh_row.set_activatable_widget(refresh)', history)

        start = self.source.index("    def _show_remote_jobs_page")
        end = self.source.index("    def _show_deployments_page", start)
        remote = self.source[start:end]
        for key in ("remote_job_definition", "remote_job_import_definition", "remote_job_deployment_service"):
            self.assertIn(f"self.tr('{key}')", remote)
        self.assertIn("self.tr('remote_job_repository')", remote)
        self.assertIn("self.tr('remote_job_select_repository')", remote)
        self.assertIn("job_row.set_activatable_widget(self.remote_job_select)", remote)
        self.assertIn("confirmation_row.set_activatable_widget(self.remote_job_confirmation)", remote)
        self.assertIn('"deployment_jobs"', remote)
        self.assertIn('"remote_repositories"', remote)
        self.assertIn('"s3_repositories"', remote)

    def test_client_job_history_uses_libadwaita_rows_without_changing_client_actions(self):
        start = self.source.index("    def _show_client_jobs_page")
        end = self.source.index("    def _show_client_job_rows", start)
        page = self.source[start:end]
        self.assertIn('title=self.tr("client_history_title")', page)
        self.assertIn("client_refresh_row.set_activatable_widget(refresh)", page)
        for callback in ("self._inspect_client_job", "self._start_client_job", "self._refresh_client_job_status"):
            self.assertIn(callback, page)
        self.assertIn('"network_interfaces"', page)
        self.assertIn('"inventory"', page)


    def test_local_operations_use_semantic_libadwaita_groups(self):
        start = self.source.index('elif page_id == "operations":')
        end = self.source.index('        else:\n            self.page_description.set_text(self.tr("screen_not_migrated"))', start)
        page = self.source[start:end]
        for title in (
            'self.tr("cap_summary_group")',
            'self.tr("cap_source_target_image")',
            'self.tr("cap_confirmation_generation")',
            'self.tr("cap_btrfs")',
            'self.tr("cap_format_protection")',
            'self.tr("cap_ddrescue")',
            'self.tr("cap_execution_tracking")',
        ):
            self.assertIn(title, page)
        for widget in (
            "self.capture_kind", "self.capture_source", "self.capture_target",
            "self.capture_image_select", "self.capture_confirmation",
            "self.capture_repository", "self.capture_passphrase",
            "self.capture_btrfs_source", "self.capture_btrfs_target",
            "self.capture_retry", "self.capture_resume", "self.capture_start",
            "self.capture_cancel", "self.capture_progress", "self.capture_result",
        ):
            self.assertIn(widget, page)
        for callback in ("self._capture_mode_changed", "self._start_disk_capture", "self._cancel_disk_capture"):
            self.assertIn(callback, page)
        self.assertIn('self.capture_confirmation.set_placeholder_text(self.tr("cap_erase_build_hint"))', page)
        hint = ast.get_source_segment(self.source, self.methods["_update_capture_confirmation_hint"])
        self.assertIn('self.capture_target.connect("notify::selected", self._update_capture_confirmation_hint)', page)
        self.assertIn('self.capture_image_select.connect("notify::selected", self._update_capture_confirmation_hint)', page)
        self.assertIn("self._update_capture_image_options()", self.source)
        self.assertIn('"restore_stratis_filesystem": "stratis_filesystem"', self.source)
        self.assertIn('"restore_proportional_disk": "disk"', self.source)
        self.assertIn('operation_id = self._selected_capture_operation_id()', self.source)
        self.assertIn('item.get("image_type") == expected_type', self.source)
        self.assertIn("self.capture_selectable_images[image_index]", self.source)
        self.assertNotIn('len(getattr(self, "capture_images", []))', self.source)
        self.assertNotIn('image = self.capture_images[image_index]', self.source)
        self.assertIn('phrase = "ERASE " + target', hint)
        self.assertIn('phrase += " FROM " + source', hint)
        self.assertIn('phrase = "BUILD " + str(images[index].get("image_id") or "")', hint)
        self.assertIn('self.capture_passphrase = Gtk.PasswordEntry()', page)
        self.assertIn("self.capture_btrfs_source_row.set_visible(is_btrfs_capture)", self.source)
        self.assertIn("self.capture_retry_row.set_visible(is_recovery)", self.source)
        self.assertIn('self.capture_retry = Gtk.DropDown.new_from_strings(["3"])', self.source)
        self.assertIn('"retry_passes": 3', self.source)
        self.assertNotIn('"retry_passes": self.capture_retry.get_selected()', self.source)
        self.assertIn("self.capture_image_id_label.set_title(", self.source)
        self.assertIn("image_id_visible = not (is_restore or is_clone or is_image_build or is_finalize)", self.source)
        self.assertIn("self.capture_image_id.set_visible(image_id_visible)", self.source)

    def test_repository_controls_use_semantic_libadwaita_groups(self):
        start = self.source.index("    def _show_repositories_page")
        end = self.source.index("    def _refresh_repositories", start)
        page = self.source[start:end]
        for key in (
            "repo_status", "repo_legacy_p2v", "repo_management",
            "repo_remote_types", "repo_s3_repositories", "repo_systemd_credentials",
        ):
            self.assertIn(f'self.tr("{key}")', page)
        for widget in (
            "self.remote_provider", "self.remote_identity", "self.remote_known_hosts",
            "self.remote_credential", "self.s3_credential", "self.credential_source",
            "self.repository_confirmation", "self.credential_confirmation",
        ):
            self.assertIn("add_row(", page)
            self.assertIn(widget, page)
        for callback in (
            "self._refresh_repositories", "self._run_repository_action",
            "self._save_ssh_repository", "self._save_s3_repository",
            "self._import_repository_credential", "self._remove_repository_credential",
            "self._remote_provider_changed",
        ):
            self.assertIn(callback, page)
        self.assertIn('self.remote_credential.set_visible(provider == "smb")', self.source)
        self.assertIn('self.remote_identity.set_visible(provider == "sshfs")', self.source)

    def test_repository_catalog_covers_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {"repo_description", "repo_status", "repo_querying", "repo_inventory",
                    "repo_legacy_p2v", "repo_management", "repo_remote_types",
                    "repo_s3_repositories", "repo_systemd_credentials", "repo_remove_phrase",
                    "repo_save_sshfs", "repo_save_s3", "repo_remove_credential",
                    "repo_s3_required_fields", "remote_job_scp_sshfs_required",
                    "remote_job_select_valid_source", "repo_definition_loaded",
                    "repo_remove_confirmation_prefix", "repo_action_running",
                    "repo_definition_saving", "repo_summary_count",
                    "repo_select_repository", "repo_select_credential", "repo_select_s3_credential",
                    "remote_job_armed_confirmation", "remote_job_confirmation",
                    "remote_job_interrupted_confirmation", "remote_job_action_running",
                    "remote_job_action_start_service", "remote_job_action_status",
                    "remote_job_action_arm", "remote_job_action_cancel",
                    "remote_job_action_reconcile", "remote_job_action_stop"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_overview_uses_semantic_libadwaita_status_groups(self):
        start = self.source.index('        if page_id == "overview":')
        end = self.source.index('        elif page_id == "inventory":', start)
        page = self.source[start:end]
        for title in (
            'self.tr("system_identity")',
            'title=self.tr("feclora_configuration")',
            'title=self.tr("system_services")',
            'title=self.tr("actions")',
        ):
            self.assertIn(title, page)
            self.assertIn("Adw.PreferencesGroup(", page)
        for widget in ("self.status_summary", "self.overview_configuration", "self.overview_services"):
            self.assertIn(widget, page)
        self.assertIn("refresh_row.set_activatable_widget(refresh)", page)
        self.assertIn('"status"', self.source)
        status_start = self.source.index("    def _show_status")
        status_end = self.source.index("    @staticmethod", status_start)
        status_callback = self.source[status_start:status_end]
        self.assertIn("self.overview_configuration.set_text(", status_callback)
        self.assertIn("self.overview_services.set_text(", status_callback)
        self.assertIn("server_configured", status_callback)
        self.assertIn("client_configured", status_callback)

    def test_images_page_uses_semantic_libadwaita_groups(self):
        start = self.source.index("    def _show_images_page")
        end = self.source.index("    def _populate_image_repositories", start)
        page = self.source[start:end]
        for key in (
            "image_catalog_group",
            "image_inspection_group",
            "image_browse_group",
            "image_extraction_group",
            "image_result_activity",
        ):
            self.assertIn(f'title=self.tr("{key}")', page)
            self.assertIn("Adw.PreferencesGroup(", page)
        self.assertIn("def add_image_row(", page)
        self.assertIn("row.add_suffix(widget)", page)
        self.assertIn("row.set_activatable_widget(widget)", page)
        for widget in (
            "self.image_repository", "self.image_select", "self.image_partition",
            "self.image_browse_path", "self.image_download_path", "self.image_cancel",
        ):
            self.assertIn(widget, page)
        for callback in (
            "self._inspect_selected_image", "self._verify_selected_image",
            "self._browse_selected_image", "self._download_selected_image_file",
            "self._extract_selected_partition", "self._cancel_image_extraction",
        ):
            self.assertIn(callback, page)
        for state in ('"images"', '"empty"', '"loading"', '"error"'):
            self.assertIn(state, page)
        self.assertIn('"remote_repositories"', page)

    def test_images_page_includes_verified_file_and_s3_repositories(self):
        self.assertIn('"remote_repositories"', self.source)
        self.assertIn("self._populate_image_repositories(result)", self.source)
        self.assertIn('"s3_repositories",', self.source)
        self.assertIn("self._populate_image_s3_repositories(result)", self.source)
        self.assertIn('item.get("mounted") and item.get("verified")', self.source)
        self.assertIn('"_repository_kind": "remote"', self.source)
        self.assertIn('"_repository_kind": "s3"', self.source)
        self.assertIn('if repository and repository.get("read_only")', self.source)
        self.assertIn('repository.get("_repository_kind") == "remote"', self.source)
        self.assertIn("if index > 0 and index - 1 < len(getattr(self, \"image_repositories\", [])):", self.source)
        self.assertIn('not repository.get("mounted") or not repository.get("verified")', self.source)

    def test_remote_job_definition_create_and_import_callbacks_are_page_scoped(self):
        create = ast.get_source_segment(self.source, self.methods["_create_remote_job"])
        imported = ast.get_source_segment(self.source, self.methods["_import_remote_job"])
        imported_done = ast.get_source_segment(self.source, self.methods["_remote_job_imported"])
        self.assertIn("page_generation = self._remote_jobs_page_generation", create)
        self.assertIn("_remote_job_action_done(", create)
        self.assertIn("page_generation = self._remote_jobs_page_generation", imported)
        self.assertIn("_remote_job_imported(result, generation)", imported)
        self.assertIn("self._remote_job_import_result = result", imported_done)
        self.assertIn("page_generation != self._remote_jobs_page_generation", imported_done)


    def test_remote_job_actions_are_bound_to_page_and_selected_job(self):
        context = ast.get_source_segment(self.source, self.methods["_remote_job_context_is_current"])
        stop = ast.get_source_segment(self.source, self.methods["_stop_remote_job_after_status"])
        submit = ast.get_source_segment(self.source, self.methods["_submit_remote_job_action"])
        done = ast.get_source_segment(self.source, self.methods["_remote_job_action_done"])
        failed = ast.get_source_segment(self.source, self.methods["_remote_job_action_failed"])
        self.assertIn("page_generation != self._remote_jobs_page_generation", context)
        self.assertIn('str(jobs[selected - 1].get("job_id") or "") == job_id', context)
        self.assertIn("_remote_job_context_is_current(page_generation, job_id)", stop)
        self.assertIn("self._submit_remote_job_action(\"stop_deployment_service\"", stop)
        self.assertIn("on_success=lambda result: self._remote_job_action_done", submit)
        self.assertIn("self._remote_job_action_results", done)
        self.assertIn("_remote_job_context_is_current(page_generation, job_id)", done)
        self.assertIn("_remote_job_context_is_current(page_generation, job_id)", failed)
        self.assertIn("self._remote_job_context_is_current(generation, job_id)", done)


    def test_server_and_pxe_action_callbacks_are_page_guarded(self):
        server_done = ast.get_source_segment(self.source, self.methods["_server_action_done"])
        server_failed = ast.get_source_segment(self.source, self.methods["_server_action_failed"])
        pxe_done = ast.get_source_segment(self.source, self.methods["_pxe_action_done"])
        pxe_failed = ast.get_source_segment(self.source, self.methods["_pxe_action_failed"])
        for callback in (server_done, server_failed, pxe_done, pxe_failed):
            self.assertIn("page_generation != self._server_status_page_generation", callback)
        self.assertIn("self._server_action_result = result", server_done)
        self.assertIn("self._server_action_results.append(result)", server_done)
        self.assertIn("self._pxe_action_result = result", pxe_done)
        self.assertIn("self._pxe_action_results.append(result)", pxe_done)
        for action in ("bootstrap_server", "renew_server_certificate", "rotate_server_keypair",
                       "start_pxe_services", "stop_pxe_services"):
            self.assertIn(f'"{action}"', self.source)
        self.assertIn("window_generation = self._server_window_page_generation", self.source)
        self.assertIn("window == self._page_generation", self.source)


    def test_network_actions_bind_both_navigation_and_request_generations(self):
        page = ast.get_source_segment(self.source, self.methods["_show_network_page"])
        apply = ast.get_source_segment(self.source, self.methods["_apply_network_profile"])
        applied = ast.get_source_segment(self.source, self.methods["_network_applied"])
        failed = ast.get_source_segment(self.source, self.methods["_network_failed"])
        self.assertIn("window_generation = self._page_generation", page)
        self.assertIn("window_generation == self._page_generation", page)
        self.assertIn("apply_generation = self._network_apply_generation", apply)
        self.assertIn("request == self._network_apply_generation", apply)
        self.assertIn("apply_generation != getattr(self, \"_network_apply_generation\", None)", applied)
        self.assertIn("window_generation != self._page_generation", failed)
        self.assertIn("current_window_generation = self._page_generation", applied)
        self.assertIn("current_window_generation == self._page_generation", applied)

    def test_tls_and_pxe_callbacks_capture_submission_context(self):
        server_page = ast.get_source_segment(self.source, self.methods["_show_server_status_page"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_server_status"])
        renew = ast.get_source_segment(self.source, self.methods["_renew_server_certificate"])
        rotate = ast.get_source_segment(self.source, self.methods["_rotate_server_keypair"])
        validate = ast.get_source_segment(self.source, self.methods["_validate_pxe_profile"])
        validated = ast.get_source_segment(self.source, self.methods["_pxe_profile_validated"])
        start = ast.get_source_segment(self.source, self.methods["_start_pxe_services"])
        stop = ast.get_source_segment(self.source, self.methods["_stop_pxe_services"])
        self.assertIn("self._server_window_page_generation = self._page_generation", server_page)
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("window_generation = self._server_window_page_generation", renew)
        self.assertIn("window_generation = self._server_window_page_generation", rotate)
        self.assertIn("snapshot=dict(profile)", validate)
        self.assertIn("self._pxe_profile = profile", validated)
        self.assertIn("window_generation != self._page_generation", validated)
        self.assertIn("profile = dict(self._pxe_profile)", start)
        self.assertIn("window_generation = self._server_window_page_generation", stop)
        self.assertIn("self._pxe_action_done(result, page, window)", stop)
        self.assertIn("window_generation = self._server_window_page_generation", stop)

    def test_server_and_pxe_refresh_callbacks_reject_navigation_staleness(self):
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_server_status"])
        pxe_repositories = ast.get_source_segment(self.source, self.methods["_refresh_pxe_answer_repositories"])
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("self._server_status_failed(error, generation)", refresh)
        self.assertIn("window_generation == self._page_generation", pxe_repositories)

    def test_pxe_answer_publish_and_revoke_callbacks_keep_job_identity(self):
        publish = ast.get_source_segment(self.source, self.methods["_publish_pxe_answer"])
        published = ast.get_source_segment(self.source, self.methods["_pxe_answer_published"])
        revoke = ast.get_source_segment(self.source, self.methods["_revoke_pxe_answer"])
        revoked = ast.get_source_segment(self.source, self.methods["_pxe_answer_revoked"])
        self.assertIn("request_generation = self._pxe_answer_action_generation", publish)
        self.assertIn("requested_job_id", published)
        self.assertIn('self._pxe_answer_action_results["publish:" + requested_job_id]', published)
        self.assertIn('{"job_id": job_id}', revoke)
        self.assertIn('self._pxe_answer_action_results["revoke:" + job_id]', revoked)
        self.assertIn('self.pxe_answer_revoke_id.get_text().strip() != job_id', revoked)

    def test_age_passphrase_status_and_secret_submission_are_page_scoped(self):
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_pxe_passphrase_status"])
        loaded = ast.get_source_segment(self.source, self.methods["_pxe_passphrase_status_loaded"])
        submit = ast.get_source_segment(self.source, self.methods["_submit_pxe_passphrase"])
        accepted = ast.get_source_segment(self.source, self.methods["_pxe_passphrase_submitted"])
        failed = ast.get_source_segment(self.source, self.methods["_pxe_passphrase_submit_failed"])
        self.assertIn("request_generation = self._pxe_passphrase_status_generation", refresh)
        self.assertIn("window_generation != self._page_generation", loaded)
        self.assertIn('{"passphrase": passphrase}', submit)
        self.assertIn("request_generation = self._pxe_passphrase_submit_generation", submit)
        self.assertIn("window_generation != self._page_generation", accepted)
        self.assertIn("self.pxe_passphrase.set_text(\"\")", accepted)
        self.assertIn("window_generation != self._page_generation", failed)
        self.assertIn('self.tr("pxe_age_worker_waiting")', loaded)
        self.assertIn('self.tr("pxe_age_phrase_delivered")', loaded)
        self.assertIn('self.tr("pxe_age_no_pending")', loaded)
        self.assertIn('self.tr("pxe_age_status_querying")', refresh)
        self.assertIn('self.tr("pxe_age_phrase_required")', submit)
        self.assertIn('self.tr("pxe_age_delivery_failed_prefix")', failed)
        self.assertIn('self.tr("pxe_age_status_failed_prefix")', self.source)
        self.assertIn('self.tr("server_status_failed_prefix")', self.source)

    def test_age_recipient_actions_use_server_page_callbacks(self):
        export = ast.get_source_segment(self.source, self.methods["_export_server_age_recipients"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_client_age_recipients"])
        self.assertIn("page_generation = self._server_status_page_generation", export)
        self.assertIn("self._server_action_done(result, page, window)", export)
        self.assertIn("page_generation = self._server_status_page_generation", refresh)
        self.assertIn("self._server_action_done(result, page, window)", refresh)

    def test_client_action_callbacks_preserve_results_and_reject_stale_views(self):
        start = self.source.index("    def _start_client_job")
        end = self.source.index("    def _show_client_job_rows", start)
        callbacks = self.source[start:end]
        self.assertIn("inspection_generation = self._client_inspection_generation", callbacks)
        self.assertIn("page_generation != self._client_page_generation", callbacks)
        self.assertIn("self._client_remote_job_results", callbacks)
        self.assertIn("status_generation != self._client_status_generation", callbacks)
        self.assertIn("current_job.get(\"job_id\")", callbacks)
        self.assertIn("on_success=lambda result: self._client_job_started", callbacks)
        self.assertIn("on_error=lambda error: self._client_job_failed", callbacks)


    def test_client_inventory_callbacks_reject_detached_page_results(self):
        page = ast.get_source_segment(self.source, self.methods["_show_client_jobs_page"])
        interfaces = ast.get_source_segment(self.source, self.methods["_populate_client_interfaces"])
        inventory = ast.get_source_segment(self.source, self.methods["_populate_client_inventory"])
        self.assertIn("window_generation = self._page_generation", page)
        self.assertIn("window_generation == self._page_generation", page)
        self.assertIn("window_generation != self._page_generation", interfaces)
        self.assertIn("window_generation != self._page_generation", inventory)

    def test_pxe_repository_callbacks_reject_detached_page_results(self):
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_pxe_answer_repositories"])
        s3 = ast.get_source_segment(self.source, self.methods["_pxe_answer_s3_repositories"])
        remote = ast.get_source_segment(self.source, self.methods["_pxe_answer_remote_repositories"])
        error = ast.get_source_segment(self.source, self.methods["_pxe_answer_repository_error"])
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("window_generation != self._page_generation", s3)
        self.assertIn("window_generation != self._page_generation", remote)
        self.assertIn("window_generation != self._page_generation", error)

    def test_client_job_history_refresh_rejects_older_responses(self):
        page = ast.get_source_segment(self.source, self.methods["_show_client_jobs_page"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_client_job_history"])
        self.assertIn('refresh.connect("clicked", self._refresh_client_job_history)', page)
        self.assertIn("self._refresh_client_job_history()", page)
        self.assertIn("self._client_history_generation", refresh)
        self.assertIn("request_generation == self._client_history_generation", refresh)
        self.assertIn("page_generation == self._client_page_generation", refresh)
        self.assertIn('"deployment_jobs"', refresh)

    def test_client_job_controls_use_semantic_libadwaita_groups(self):
        start = self.source.index("    def _show_client_jobs_page")
        end = self.source.index("    def _show_client_job_rows", start)
        page = self.source[start:end]
        for title in (
            'self.tr("client_connection_group")',
            'self.tr("client_local_target")',
            'self.tr("client_transfer_protection")',
            'self.tr("client_execution_tracking")',
        ):
            self.assertIn(f"title={title}", page)
        for widget in (
            "self.client_server_host", "self.client_job_id", "self.client_interface",
            "self.client_target", "self.client_compression", "self.client_encrypt",
            "self.client_igmp", "self.client_confirmation",
        ):
            self.assertIn(f"row.add_suffix({widget})", page)
        for callback in (
            "self._inspect_client_job", "self._start_client_job",
            "self._refresh_client_job_status", "self._update_client_confirmation",
        ):
            self.assertIn(callback, page)
        self.assertIn('self.client_confirmation.set_placeholder_text(self.tr("client_confirmation_hint"))', page)
        self.assertIn('"network_interfaces"', page)
        self.assertIn('"inventory"', page)


    def test_raw_disk_capture_supports_one_shot_age_passphrase_delivery(self):
        self.assertIn("self.capture_passphrase = Gtk.PasswordEntry()", self.source)
        self.assertIn('"provide_capture_passphrase"', self.source)
        self.assertIn('params["encrypt_passphrase"] = True', self.source)
        self.assertIn("self.capture_passphrase.set_text(\"\")", self.source)
        self.assertIn("self._capture_passphrase_failed", self.source)

    def test_capture_failure_is_page_and_request_scoped(self):
        start = self.source.index("    def _capture_failed")
        end = self.source.index("    def _refresh_status", start)
        callback = self.source[start:end]
        self.assertIn("self._capture_action_errors[key] = str(error)", callback)
        self.assertIn("page_generation != self._page_generation", self.source)
        self.assertIn("request_generation != getattr(self, \"_capture_request_generation\", None)", callback)
        self.assertIn('self.capture_passphrase.set_text("")', callback)
        self.assertIn("self.capture_cancel.set_sensitive(False)", callback)

    def test_local_operation_callbacks_keep_identity_and_secret_per_request(self):
        submit = self.source[self.source.index("    def _submit_capture_operation"):self.source.index("    def _capture_view_is_current")]
        accepted = self.source[self.source.index("    def _capture_accepted"):self.source.index("    def _capture_passphrase_delivered")]
        poll = ast.get_source_segment(self.source, self.methods["_poll_capture_status"])
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        page = self.source[self.source.index('elif page_id == "operations":'):self.source.index('        else:\n            self.page_description.set_text(self.tr("screen_not_migrated"))', self.source.index('elif page_id == "operations":'))]
        self.assertIn("passphrase: str = ", submit)
        self.assertIn("request_generation", submit)
        self.assertIn("page_generation", submit)
        self.assertIn('self._local_operation_results[operation_id]', accepted)
        self.assertIn('"passphrase": passphrase', accepted)
        self.assertIn("lambda status: self._show_capture_status(status, operation_id, page_generation)", poll)
        self.assertIn("self._capture_view_is_current(page_generation, operation_id)", status)
        self.assertIn("self._poll_capture_status(active_operation_id, operations_page_generation)", page)

    def test_p2v_and_image_status_reject_mismatched_operation_ids_and_retry(self):
        p2v = ast.get_source_segment(self.source, self.methods["_p2v_operation_status_loaded"])
        image = ast.get_source_segment(self.source, self.methods["_show_image_extraction_status"])
        for callback, poller in ((p2v, "_poll_p2v_operation"), (image, "_poll_image_extraction")):
            self.assertIn('status.get("operation_id") not in (None, operation_id)', callback)
            self.assertIn("self.tr('p2v_retrying')" if poller == "_poll_p2v_operation" else 'self.tr("image_status_mismatch")', callback)
            self.assertIn(poller, callback)
        self.assertEqual(p2v.count('status.get("operation_id") not in (None, operation_id)'), 1)
        self.assertLess(p2v.index('status.get("operation_id") not in'), p2v.index('["status"] = status'))
        self.assertLess(image.index('status.get("operation_id") not in'), image.index('["status"] = status'))

    def test_local_operation_status_polling_is_bound_to_operation_id(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        failed = ast.get_source_segment(self.source, self.methods["_capture_status_failed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_disk_capture"])
        self.assertIn('{"operation_id": operation_id}', self.source[self.source.index('    def _poll_capture_status'):self.source.index('    def _show_capture_status')])
        self.assertIn("lambda: self._poll_capture_status(operation_id, page_generation)", status)
        self.assertIn("lambda: self._poll_capture_status(operation_id, page_generation)", failed)
        self.assertIn('"operation_id": operation_id', cancel)
        self.assertIn("operation_id=operation_id", cancel)


    def test_restore_profiles_use_libadwaita_preference_groups(self):
        start = self.source.index("    def _show_restore_profiles_page")
        end = self.source.index("    def _populate_profile_inventory", start)
        page = self.source[start:end]
        self.assertEqual(page.count("Adw.PreferencesGroup("), 3)
        self.assertIn('title=self.tr("profile_source_target")', page)
        self.assertIn('title=self.tr("profile_definition")', page)
        self.assertIn('title=self.tr("profile_execution")', page)
        self.assertIn("row.add_suffix(widget)", page)
        self.assertIn("row.set_activatable_widget(widget)", page)
        self.assertIn('self.profile_confirmation.set_placeholder_text(self.tr("profile_confirmation_hint"))', page)
        self.assertIn("self.profile_cancel.set_sensitive(False)", page)
        self.assertIn('"inventory"', page)
        self.assertIn('"remote_repositories"', page)


    def test_operation_log_uses_libadwaita_preference_groups(self):
        start = self.source.index("    def _show_operation_log_page")
        end = self.source.index("    def _show_recovery_jobs_page", start)
        page = self.source[start:end]
        self.assertEqual(page.count("Adw.PreferencesGroup("), 4)
        self.assertIn('title=self.tr("oplog_status")', page)
        self.assertIn('title=self.tr("oplog_cancel_group")', page)
        self.assertIn('title=self.tr("oplog_registered")', page)
        self.assertIn("row.set_activatable_widget(self.operation_select)", page)
        self.assertIn("row.set_activatable_widget(cancel)", page)
        self.assertIn('self.operation_confirmation.set_placeholder_text(self.tr("oplog_confirmation_hint"))', page)
        self.assertIn('title=self.tr("oplog_empty")', page)
        self.assertIn("self._refresh_operation_log(None)", page)

    def test_operation_log_catalog_covers_three_locales(self):
        from feclora.ui_catalog import MESSAGES
        required = {"oplog_description", "oplog_status", "oplog_cancel_group",
                    "oplog_cancel_desc", "oplog_confirmation_hint", "oplog_request_cancel",
                    "oplog_registered", "oplog_inspection_errors", "oplog_empty",
                    "oplog_manual_review", "oplog_do_not_repeat", "oplog_not_cancellable",
                    "oplog_select_record", "oplog_cannot_cancel", "oplog_cancel_response_mismatch",
                    "oplog_cancel_requested", "oplog_cancel_failed", "oplog_read_failed"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_restore_profile_callbacks_are_page_and_request_scoped(self):
        page = self.source[self.source.index("    def _show_restore_profiles_page"):self.source.index("    def _populate_profile_inventory")]
        load = ast.get_source_segment(self.source, self.methods["_load_restore_profiles_for_repository"])
        create = ast.get_source_segment(self.source, self.methods["_create_restore_profile"])
        accepted = ast.get_source_segment(self.source, self.methods["_restore_profile_operation_accepted"])
        failed = ast.get_source_segment(self.source, self.methods["_profile_failed"])
        self.assertIn("self._profile_page_generation = self._page_generation", page)
        self.assertIn("page_generation == self._page_generation", page)
        self.assertIn("page_generation == self._page_generation and generation == self._profile_repository_generation", load)
        self.assertIn("request_generation", create)
        self.assertIn('request_kind="create"', create)
        execute = self.source[self.source.index("    def _execute_selected_restore_profile"):self.source.index("    def _restore_profile_operation_accepted")]
        self.assertIn('request_kind="execute"', execute)
        self.assertIn('request_kind == "create"', failed)
        self.assertIn("request_is_current", accepted)
        self.assertIn("self._latest_profile_operation_id = operation_id", accepted)
        self.assertIn("page_generation != self._page_generation", failed)

    def test_restore_profile_cancel_failure_reenables_retry(self):
        failed = ast.get_source_segment(self.source, self.methods["_profile_failed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_restore_profile_operation"])
        self.assertIn("self.profile_cancel.set_sensitive(False)", cancel)
        self.assertIn("operation_id is not None and hasattr(self, \"profile_cancel\")", failed)
        self.assertIn("self.profile_cancel.set_sensitive(True)", failed)
        self.assertIn("operation_id != getattr(self, \"profile_operation_id\", None)", failed)

    def test_restore_profile_status_rejects_mismatched_operation_identity_and_retries(self):
        status = ast.get_source_segment(self.source, self.methods["_show_restore_profile_operation_status"])
        self.assertIn('status.get("operation_id") not in (None, operation_id)', status)
        self.assertIn('self._profile_operation_errors[operation_id] = message', status)
        self.assertIn('lambda: self._poll_restore_profile_operation(operation_id, page_generation)', status)
        self.assertLess(status.index('status.get("operation_id") not in'), status.index('["status"] = status'))
        self.assertIn('operation_id == getattr(self, "profile_operation_id", None)', status)

    def test_restore_profile_status_polling_keeps_operation_identity(self):
        poll = ast.get_source_segment(self.source, self.methods["_poll_restore_profile_operation"])
        status = ast.get_source_segment(self.source, self.methods["_show_restore_profile_operation_status"])
        page = self.source[self.source.index("    def _show_restore_profiles_page"):self.source.index("    def _populate_profile_inventory")]
        self.assertIn('{"operation_id": operation_id}', poll)
        self.assertIn("_show_restore_profile_operation_status(status, operation_id, page_generation)", poll)
        self.assertIn("operation_id != getattr(self, \"profile_operation_id\", None)", status)
        self.assertIn("_poll_restore_profile_operation(pending_operation_id, page_generation)", page)
        self.assertIn('self._profile_operation_results.setdefault(operation_id, {})["status"] = status', status)

    def test_operation_log_cancel_success_checks_response_identity_and_request_state(self):
        callback = ast.get_source_segment(self.source, self.methods["_operation_cancelled"])
        self.assertIn('result.get("operation_id") != operation_id', callback)
        self.assertIn('self._operation_log_failed(', callback)
        self.assertIn('result.get("requested") is True', callback)
        self.assertIn('self.tr("oplog_cancel_worker")', callback)

    def test_operation_log_cancel_feedback_is_scoped_to_selected_operation(self):
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_selected_logged_operation"])
        done = ast.get_source_segment(self.source, self.methods["_operation_cancelled"])
        failed = ast.get_source_segment(self.source, self.methods["_operation_log_failed"])
        self.assertIn("page_generation = self._operation_log_page_generation", cancel)
        self.assertIn("_operation_cancelled(result, operation_id, page_generation)", cancel)
        self.assertIn("selected_id != operation_id", done)
        self.assertIn("page_generation != self._page_generation", done)
        self.assertIn("self._operation_log_errors[operation_id] = str(error)", failed)

    def test_recovery_jobs_use_libadwaita_preference_groups(self):
        start = self.source.index("    def _show_recovery_jobs_page")
        end = self.source.index("    def _refresh_recovery_jobs", start)
        page = self.source[start:end]
        self.assertEqual(page.count("Adw.PreferencesGroup("), 3)
        self.assertIn('title=self.tr("recovery_status")', page)
        self.assertIn('title=self.tr("recovery_jobs")', page)
        self.assertIn('title=self.tr("recovery_inspection_errors")', page)
        self.assertIn('title=self.tr("recovery_empty")', page)
        self.assertIn("row.set_activatable_widget(refresh)", page)
        self.assertIn("self._refresh_recovery_jobs(None)", page)

    def test_history_recovery_and_client_views_surface_inspection_errors(self):
        identifiers = ast.get_source_segment(self.source, self.methods["_inspection_error_identifiers"])
        warning = ast.get_source_segment(self.source, self.methods["_set_inspection_warning"])
        history = ast.get_source_segment(self.source, self.methods["_show_history_rows"])
        recovery = ast.get_source_segment(self.source, self.methods["_show_recovery_jobs"])
        client = ast.get_source_segment(self.source, self.methods["_show_client_job_rows"])
        self.assertIn('response.get("inspection_errors")', identifiers)
        self.assertIn('self.tr("history_inspection_warning")', warning)
        self.assertIn("self.history_inspection_group.set_visible(bool(inspection_errors))", history)
        self.assertIn("self.recovery_jobs_inspection_group.set_visible(bool(inspection_errors))", recovery)
        self.assertIn("self.client_history_inspection_row.set_visible(bool(inspection_errors))", client)

    def test_client_inventory_summary_does_not_overwrite_job_history_status(self):
        page = self.source[
            self.source.index("    def _show_client_jobs_page"):
            self.source.index("    def _refresh_client_job_history")
        ]
        inventory = ast.get_source_segment(self.source, self.methods["_update_client_inventory_summary"])
        history = ast.get_source_segment(self.source, self.methods["_show_client_job_rows"])
        self.assertIn("self.client_inventory_summary", page)
        self.assertIn("self.client_inventory_summary.set_text", inventory)
        self.assertNotIn("self.history_summary.set_text", inventory)
        self.assertIn("self.history_summary.set_text", history)

    def test_raw_disk_capture_preserves_exclusive_age_encryption_modes(self):
        page = self.source[self.source.index('elif page_id == "operations":'):self.source.index('        else:\n            self.page_description.set_text(self.tr("screen_not_migrated"))', self.source.index('elif page_id == "operations":'))]
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        toggle = ast.get_source_segment(self.source, self.methods["_capture_encryption_changed"])
        self.assertIn('Gtk.CheckButton(label=self.tr("cap_age_encrypt"))', page)
        self.assertIn('Gtk.CheckButton(label=self.tr("cap_passphrase_encrypt"))', page)
        self.assertIn('self.capture_encrypt.connect("toggled", self._capture_encryption_changed)', page)
        self.assertIn('self.capture_passphrase_toggle.connect("toggled", self._capture_encryption_changed)', page)
        self.assertIn("self.capture_passphrase_toggle.set_active(False)", toggle)
        self.assertIn("self.capture_encrypt.set_active(False)", toggle)
        self.assertIn('recipient_encryption_visible = operation_id in {"capture_disk", "capture_partition", "capture_logical_volume", "capture_stratis_filesystem", "capture_btrfs_subvolume"}', mode)
        self.assertIn('passphrase_encryption_visible = operation_id == "capture_disk"', mode)
        self.assertIn('"encrypt": (self.capture_encrypt.get_active() or passphrase_encryption) and not qcow2', start)
        self.assertIn('if operation_id == "capture_disk" and not qcow2 and self.capture_passphrase_toggle.get_active():', start)
        self.assertIn('params["encrypt_passphrase"] = True', start)
        self.assertIn("capture_passphrase = self.capture_passphrase.get_text()", start)

    def test_operation_catalog_covers_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {"cap_description", "cap_operation", "cap_capture_disk", "cap_restore_disk",
                    "cap_clone_disk", "cap_confirmation_hint", "cap_age_encrypt",
                    "cap_passphrase_encrypt", "cap_ddrescue", "cap_execution_tracking",
                    "cap_start_capture", "cap_cancel_active",
                    "cap_select_image_repository_required", "cap_full_disk_image_required",
                    "cap_repository_writable_required", "cap_absolute_iso_required",
                    "cap_confirmation_prefix", "cap_target_identity_required",
                    "cap_deployment_job_json_invalid_prefix", "cap_deployment_job_json_object",
                    "cap_bundle_name_required", "cap_requesting_generation",
                    "cap_compatible_target_required", "cap_distinct_devices_required",
                    "cap_compatible_image_required", "cap_image_type_mismatch",
                    "cap_reference_source_required", "cap_refresh_inventory_identity",
                    "cap_target_smaller_than_source", "cap_requesting_destructive",
                    "cap_recovery_job_id_required", "cap_requesting_recovery_finalization",
                    "cap_disk_recovery_id_required", "cap_requesting_ddrescue",
                    "cap_stream_destination_required", "cap_requesting_btrfs_receive",
                    "cap_btrfs_receive_required", "cap_incremental_parent_absolute",
                    "cap_requesting_btrfs_capture", "cap_source_image_id_required",
                    "cap_requesting_p2v", "cap_source_disk_required", "cap_invalid_identifier",
                    "cap_encryption_phrase_required", "cap_requesting_capture",
                    "cap_operation_accepted_prefix", "cap_operation_failed_prefix",
                    "cap_age_phrase_delivered", "cap_age_delivery_failed_prefix",
                    "cap_no_compression", "credential_source_path_hint",
                    "cap_disks", "cap_disks_for_ddrescue", "cap_proportional_source_disks",
                    "cap_p2v_source_disks", "cap_clone_source_disks", "cap_partitions",
                    "cap_healthy_lvm_volumes", "cap_stratis_xfs", "cap_btrfs_subvolumes_manual",
                    "cap_restore_target_disks", "cap_restore_target_partitions",
                    "cap_recovery_deployment_artifacts", "cap_recovery_finalization",
                    "cap_no_compatible_devices", "cap_no_compatible_targets", "cap_detected_count",
                    "cap_stream_id_title", "cap_recovery_job_id_title", "cap_recovery_id_title",
                    "cap_image_id_title", "cap_start_ddrescue_recovery", "cap_finalize_ddrescue_recovery",
                    "cap_start_restore", "cap_start_clone", "cap_build_recovery_iso",
                    "cap_build_deployment_bundle", "cap_start_capture_label",
                    "cap_operation_status_prefix", "cap_operation_terminal_prefix",
                    "cap_progress_query_failed_prefix", "cap_cancel_requested_warning"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))



    def test_server_and_pxe_action_callbacks_use_captured_window_generation(self):
        server_done = ast.get_source_segment(self.source, self.methods["_server_action_done"])
        server_failed = ast.get_source_segment(self.source, self.methods["_server_action_failed"])
        pxe_done = ast.get_source_segment(self.source, self.methods["_pxe_action_done"])
        pxe_failed = ast.get_source_segment(self.source, self.methods["_pxe_action_failed"])
        self.assertIn("window_generation != self._page_generation", server_done)
        self.assertIn("window_generation != self._page_generation", server_failed)
        self.assertIn("window_generation != self._page_generation", pxe_done)
        self.assertIn("window_generation != self._page_generation", pxe_failed)
        for action in ("_bootstrap_server", "_renew_server_certificate", "_rotate_server_keypair",
                       "_export_server_age_recipients", "_refresh_client_age_recipients"):
            method = ast.get_source_segment(self.source, self.methods[action])
            self.assertIn("window_generation = self._server_window_page_generation", method)
            self.assertIn("window=window_generation", method)
            self.assertIn("_server_action_done(result, page, window)", method)
            self.assertIn("_server_action_failed(error, page, window)", method)
        start = ast.get_source_segment(self.source, self.methods["_start_pxe_services"])
        stop = ast.get_source_segment(self.source, self.methods["_stop_pxe_services"])
        self.assertIn("window=window_generation", start)
        self.assertIn("window=window_generation", stop)


    def test_system_and_inventory_catalog_cover_three_locales(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "sys_querying", "sys_querying_configuration", "sys_querying_services",
            "sys_server_configured", "sys_server_not_configured", "sys_client_configured",
            "sys_client_not_configured", "sys_no_services", "sys_server_detail",
            "sys_client_detail", "sys_yes", "sys_no", "sys_service_prefix",
            "sys_certificate_prefix", "sys_no_details", "sys_no_services_or_certs",
            "inv_reading", "inv_no_devices", "inv_api_no_devices", "inv_count",
            "inv_no_path", "inv_device_desc", "inv_type", "inv_size", "inv_model",
            "inv_filesystem", "inv_mounts",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_system_and_inventory_dynamic_labels_use_translation_catalog(self):
        status = self.source[self.source.index("    def _show_status"):self.source.index("    @staticmethod", self.source.index("    def _show_status"))]
        inventory = self.source[self.source.index("    def _inventory_device_subtitle"):self.source.index("    def _select_placeholder")]
        for key in ("sys_no_services", "sys_server_detail", "sys_client_detail",
                    "sys_no_details", "sys_no_services_or_certs"):
            self.assertIn(key, status)
        for key in ("inv_type", "inv_size", "inv_model", "inv_filesystem", "inv_mounts"):
            self.assertIn(key, inventory)

    def test_credential_removal_checks_repository_references_and_clears_confirmation(self):
        remove = ast.get_source_segment(self.source, self.methods["_remove_repository_credential"])
        self.assertIn("credentials_by_identity", remove)
        self.assertIn("credential_refs", remove)
        self.assertIn('credentials_by_identity[0].get("path") in refs', remove)
        self.assertIn("self.tr('repo_credential_in_use')", remove)
        self.assertIn('self.tr("repo_s3_required_fields")', self.source)
        self.assertIn('self.tr("remote_job_scp_sshfs_required")', self.source)
        self.assertIn('self.tr("remote_job_select_valid_source")', self.source)
        completed = ast.get_source_segment(self.source, self.methods["_repository_action_done"])
        self.assertIn("self.credential_confirmation.set_text", completed)


    def test_visual_remote_job_form_labels_exist_in_supported_ui_dictionaries(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "remote_job_form_clone_source", "remote_job_form_authorized_clients",
            "remote_job_form_network_interface", "remote_job_form_start_policy",
            "remote_job_form_expected_clients", "remote_job_form_multicast_group",
            "remote_job_form_multicast_port", "remote_job_form_post_action",
            "remote_job_form_confirm_destructive", "remote_job_form_advanced_json",
            "remote_job_form_save_subtitle", "remote_job_form_image_placeholder",
            "remote_job_form_clone_placeholder", "remote_job_form_repository_placeholder",
            "remote_job_form_clients_placeholder", "remote_job_form_interface_placeholder",
            "remote_job_form_expected_placeholder", "remote_job_form_multicast_group_placeholder",
            "remote_job_form_multicast_port_placeholder",
            "remote_job_form_restore", "remote_job_form_save", "remote_job_form_clone",
            "remote_job_form_disk", "remote_job_form_partition", "remote_job_form_logical_volume",
            "remote_job_form_unicast", "remote_job_form_multicast",
            "remote_job_form_manual", "remote_job_form_expected_policy",
            "remote_job_form_none", "remote_job_form_reboot", "remote_job_form_poweroff",
            "remote_job_form_valid", "remote_job_form_required", "remote_job_form_invalid",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_remote_job_visual_builder_writes_parseable_json_with_real_newline(self):
        changed = ast.get_source_segment(self.source, self.methods["_remote_job_form_changed"])
        create = ast.get_source_segment(self.source, self.methods["_create_remote_job_from_form"])
        self.assertIn('json.dumps(payload, ensure_ascii=False, indent=2) + "\\n"', changed)
        self.assertIn('json.dumps(job, ensure_ascii=False, indent=2) + "\\n"', create)
        self.assertNotIn('indent=2) + "\\\\n"', changed)
        self.assertNotIn('indent=2) + "\\\\n"', create)

    def test_remote_jobs_page_uses_visual_builder_with_advanced_json_fallback(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        self.assertIn("self.remote_job_form = {}", page)
        self.assertIn("self._create_remote_job_from_form", page)
        self.assertIn('Gtk.Expander(label=self.tr("remote_job_form_advanced_json"))', page)
        self.assertIn('self._remote_job_form_changed()', page)
        self.assertIn('self.remote_job_form_rows["source_device"].set_visible(operation == "clone")', self.source)
        self.assertIn('self.api.submit(\n            "create_deployment_job", {"job": job}', self.source)
        form_payload = ast.get_source_segment(self.source, self.methods["_remote_job_form_payload"])
        self.assertIn("build_job_definition", form_payload)
        self.assertIn("confirm_destructive=", form_payload)
        self.assertIn('action == "create_deployment_job_visual"', self.source)
        action_done = ast.get_source_segment(self.source, self.methods["_remote_job_action_done"])
        self.assertIn('if action == "create_deployment_job_visual":', action_done)
        self.assertIn("self._remote_job_form_id = None", action_done)

    def test_frontend_uses_libadwaita_application_shell(self):
        self.assertIn('gi.require_version("Adw", "1")', self.source)
        self.assertIn("Adw.ApplicationWindow(application=application)", self.source)
        self.assertIn("Adw.ToolbarView()", self.source)
        self.assertIn("Adw.HeaderBar()", self.source)
        self.assertIn("Adw.WindowTitle.new(title, subtitle)", self.source)
        self.assertIn("Adw.Clamp()", self.source)
        self.assertIn("Adw.ToastOverlay()", self.source)
        self.assertIn("Adw.Toast.new(message)", self.source)
        self.assertIn('app = Adw.Application(application_id="org.feclora.Appliance")', self.source)
        self.assertNotIn("Gtk.ApplicationWindow(application=application)", self.source)

    def test_navigation_uses_adaptive_libadwaita_split_view(self):
        self.assertIn("Adw.NavigationSplitView()", self.source)
        self.assertIn("Adw.NavigationPage.new(sidebar_scroller, \"Feclora\")", self.source)
        self.assertIn("Adw.NavigationPage.new(content, self.tr(\"overview\"))", self.source)
        self.assertIn("self.navigation_split.set_min_sidebar_width(220)", self.source)
        self.assertIn("self.navigation_split.set_sidebar_width_fraction(0.25)", self.source)
        self.assertIn('self.navigation_split.connect("notify::collapsed"', self.source)
        self.assertIn("self.navigation_split.set_show_content(True)", self.source)
        self.assertIn("self.navigation_split.set_show_content(False)", self.source)
        self.assertIn("self.window_title.set_title(page_title)", self.source)

    def test_navigation_sidebar_uses_activatable_libadwaita_rows(self):
        method = ast.get_source_segment(self.source, self.methods["_show_navigation"])
        self.assertIn('Adw.PreferencesGroup(title=self.tr("sections"))', method)
        self.assertIn("Adw.ActionRow(title=self.tr(PAGE_MESSAGE_KEYS[page_id]))", method)
        self.assertIn('row.connect("activated", self._select_page, page_id)', method)
        self.assertIn("row.set_activatable(True)", method)
        self.assertIn("self.navigation_rows[page_id] = row", method)
        self.assertNotIn("Gtk.Button(label=self.tr(PAGE_MESSAGE_KEYS[page_id]))", method)

    def test_every_catalog_navigation_page_has_a_gtk_route(self):
        catalog = ast.parse(Path("feclora/ui_catalog.py").read_text(encoding="utf-8"))
        pages_node = next(
            node for node in catalog.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "PAGES" for target in node.targets)
        )
        pages = ast.literal_eval(pages_node.value)
        select = ast.get_source_segment(self.source, self.methods["_select_page"])
        for page_id, _label in pages:
            with self.subTest(page_id=page_id):
                self.assertIn(f'page_id == "{page_id}"', select)

    def test_navigation_marks_the_current_page_in_sidebar(self):
        show = ast.get_source_segment(self.source, self.methods["_show_navigation"])
        select = ast.get_source_segment(self.source, self.methods["_select_page"])
        self.assertIn("self.navigation_icons: dict[str, Gtk.Image] = {}", show)
        self.assertIn("self.navigation_icons[page_id] = icon", show)
        self.assertIn('row.set_subtitle(self.tr("current_page") if selected else "")', select)
        self.assertIn('icon.set_from_icon_name("emblem-ok-symbolic" if selected else "go-next-symbolic")', select)
        self.assertIn("for navigation_id, row in self.navigation_rows.items()", select)

    def test_continue_waits_for_saved_keyboard_layout_or_manual_choice(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        changed = ast.get_source_segment(self.source, self.methods["_keyboard_selection_changed"])
        accepted = ast.get_source_segment(self.source, self.methods["_accept_keyboard_layout"])
        self.assertIn("self._keyboard_preferences_loaded = False", init)
        self.assertIn("self.continue_button.set_sensitive(self._keyboard_preferences_loaded or self._keyboard_selection_touched)", welcome)
        self.assertIn("self.continue_button.set_sensitive(True)", changed)
        self.assertIn("self._keyboard_preferences_loaded = True", accepted)
        self.assertIn("self.continue_button.set_sensitive(True)", accepted)

    def test_initial_keyboard_query_does_not_overwrite_manual_selection(self):
        init = ast.get_source_segment(self.source, self.methods["__init__"])
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        changed = ast.get_source_segment(self.source, self.methods["_keyboard_selection_changed"])
        accepted = ast.get_source_segment(self.source, self.methods["_accept_keyboard_layout"])
        self.assertIn("self._keyboard_selection_touched = False", init)
        self.assertIn('connect("notify::selected", self._keyboard_selection_changed)', welcome)
        self.assertIn("self._keyboard_selection_touched = True", changed)
        self.assertIn("if not self._keyboard_selection_touched:", accepted)
        self.assertIn("self._keyboard_layout_loading = True", accepted)
        self.assertIn("finally:", accepted)
        self.assertIn("self._keyboard_layout_loading = False", accepted)

    def test_async_callbacks_are_guarded_against_replaced_views(self):
        apply_method = ast.get_source_segment(self.source, self.methods["_apply_keyboard"])
        applied_method = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        select_method = ast.get_source_segment(self.source, self.methods["_select_page"])
        self.assertIn("welcome_generation = self._welcome_generation", apply_method)
        self.assertIn("welcome_generation != self._welcome_generation", applied_method)
        self.assertIn("self._page_generation = getattr(self, \"_page_generation\", 0) + 1", select_method)
        self.assertIn("page_generation != self._page_generation", self.source)

    def test_frontend_fails_closed_to_native_wayland(self):
        self.assertIn('os.environ["GDK_BACKEND"] = "wayland"', self.source)
        self.assertIn('os.environ["GSK_RENDERER"] = "cairo"', self.source)
        self.assertIn('os.environ["GDK_DISABLE"] = "gl,egl,glx,vulkan,dmabuf"', self.source)
        self.assertIn('os.environ.pop("DISPLAY", None)', self.source)
        self.assertIn('if not os.environ.get("WAYLAND_DISPLAY")', self.source)

    def test_wayland_environment_is_set_and_required_before_gtk_import(self):
        gtk_import = self.source.index("import gi")
        backend = self.source.index('os.environ["GDK_BACKEND"] = "wayland"')
        renderer = self.source.index('os.environ["GSK_RENDERER"] = "cairo"')
        graphics_disable = self.source.index('os.environ["GDK_DISABLE"] = "gl,egl,glx,vulkan,dmabuf"')
        display_cleanup = self.source.index('os.environ.pop("DISPLAY", None)')
        display_guard = self.source.index('if not os.environ.get("WAYLAND_DISPLAY"):')
        self.assertLess(backend, gtk_import)
        self.assertLess(renderer, gtk_import)
        self.assertLess(graphics_disable, gtk_import)
        self.assertLess(display_cleanup, gtk_import)
        self.assertLess(display_guard, gtk_import)
        self.assertIn("raise RuntimeError(", self.source[display_guard:gtk_import])

    def test_import_fails_without_wayland_display_before_loading_gi(self):
        environment = os.environ.copy()
        environment.pop("WAYLAND_DISPLAY", None)
        environment["DISPLAY"] = ":99"
        source_root = str(Path(".").resolve())
        environment["PYTHONPATH"] = source_root + os.pathsep + environment.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-c", "import feclora.gui_gtk"],
            cwd=Path.cwd(), env=environment, capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WAYLAND_DISPLAY is unset", result.stderr)
        self.assertNotIn("No module named 'gi'", result.stderr)

    def test_validator_runs_gtk_boot_docs_and_unit_checks(self):
        validator = (ROOT / "build/validate.sh").read_text(encoding="utf-8")
        self.assertIn("bash build/validate-gtk-candidate.sh", validator)
        candidate_validator = (ROOT / "build/validate-gtk-candidate.sh").read_text(encoding="utf-8")
        self.assertIn('grep -Fxq "$package" "$KS"', candidate_validator)
        self.assertIn('weston gtk4 libadwaita python3-gobject python3-cairo', candidate_validator)
        self.assertNotIn("wayland-rpms", candidate_validator)
        self.assertIn('os.environ["GSK_RENDERER"] = "cairo"', self.source)
        self.assertIn("python3 build/check_docs.py", validator)
        build_script = (ROOT / "build/build-iso.sh").read_text(encoding="utf-8")
        self.assertIn('python3 "${ROOT_DIR}/build/compile_translations.py"', build_script)
        self.assertIn("python3 -m unittest discover", validator)
        self.assertIn("feclora/ui_api.py", validator)

    def test_welcome_uses_semantic_libadwaita_preference_groups(self):
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        for title in ('self.tr("language_group_title")', 'self.tr("keyboard_group_title")', 'self.tr("actions")'):
            self.assertIn(title, welcome)
        self.assertEqual(welcome.count("Adw.PreferencesGroup("), 3)
        self.assertIn("Adw.ActionRow(", welcome)
        self.assertIn("self.keyboard_selection", welcome)
        self.assertIn("self.keyboard_dropdown.set_selected(", welcome)
        self.assertIn("set_activatable_widget", welcome)

    def test_welcome_callbacks_do_not_mutate_stale_widgets(self):
        welcome = ast.get_source_segment(self.source, self.methods["_show_welcome"])
        apply = ast.get_source_segment(self.source, self.methods["_apply_keyboard"])
        applied = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        terminal = ast.get_source_segment(self.source, self.methods["_open_root_terminal"])
        continue_method = ast.get_source_segment(self.source, self.methods["_continue"])
        self.assertIn('self._welcome_generation = getattr(self, "_welcome_generation", 0) + 1', welcome)
        self.assertIn('self._welcome_generation = getattr(self, "_welcome_generation", 0) + 1', continue_method)
        self.assertIn("welcome_generation = self._welcome_generation", apply)
        self.assertIn("_keyboard_layout_applied(layout, welcome_generation)", apply)
        self.assertIn("welcome_generation != self._welcome_generation", applied)
        self.assertIn("self.keyboard_layout = layout", applied)
        self.assertIn("self.toast_overlay.add_toast(", terminal)
        self.assertNotIn("self.status.set_text", terminal)

    def test_continue_configures_weston_before_controlled_restart(self):
        continue_method = ast.get_source_segment(self.source, self.methods["_continue"])
        accepted = ast.get_source_segment(self.source, self.methods["_welcome_configuration_applied"])
        failed = ast.get_source_segment(self.source, self.methods["_welcome_configuration_failed"])
        self.assertIn('"configure_wayland_keyboard"', continue_method)
        self.assertIn('"layout": layout', continue_method)
        self.assertIn('"language": self.language', continue_method)
        self.assertIn("self.continue_button.set_sensitive(False)", continue_method)
        self.assertIn("_welcome_configuration_applied(layout, welcome_generation)", continue_method)
        self.assertIn('self.tr("wayland_restart_requested")', accepted)
        self.assertNotIn("self._show_navigation()", accepted)
        self.assertIn("self.continue_button.set_sensitive(True)", failed)
        self.assertIn("welcome_generation != self._welcome_generation", failed)

    def test_keyboard_layout_selection_is_preserved_after_apply(self):
        apply = ast.get_source_segment(self.source, self.methods["_apply_keyboard"])
        accepted = ast.get_source_segment(self.source, self.methods["_keyboard_layout_applied"])
        self.assertIn('"set_keyboard_layout"', apply)
        self.assertIn("_keyboard_layout_applied(layout, welcome_generation)", apply)
        self.assertIn("self.keyboard_layout = layout", accepted)
        self.assertIn("self.keyboard_selection = layout", accepted)
        language = ast.get_source_segment(self.source, self.methods["_language_changed"])
        self.assertIn("self.keyboard_selection = KEYBOARD_LAYOUTS[keyboard_index][1]", language)
        self.assertIn("apply_ok", accepted)
    def test_operation_form_displays_contextual_workflow_guidance(self):
        operations_page = ast.get_source_segment(self.source, self.methods["_select_page"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn("self.capture_workflow_hint = Gtk.Label", operations_page)
        self.assertIn("self.capture_workflow_hint.set_wrap(True)", operations_page)
        for key in (
            "cap_guidance_capture_disk", "cap_guidance_capture_partition",
            "cap_guidance_restore", "cap_guidance_clone", "cap_guidance_batch",
            "cap_guidance_p2v", "cap_guidance_recovery", "cap_guidance_other",
        ):
            self.assertIn(key, mode)
        self.assertIn("self.capture_workflow_hint.set_text(self.tr(guidance_key))", mode)

    def test_capture_passphrase_is_not_retained_in_frontend_state(self):
        self.assertNotIn("_capture_requests", self.source)
        accepted = ast.get_source_segment(self.source, self.methods["_capture_accepted"])
        self.assertIn('"provide_capture_passphrase"', accepted)
        self.assertIn('"passphrase": passphrase', accepted)

    def test_restore_and_clone_operations_initialize_optional_capture_secret(self):
        method_node = self.methods["_start_disk_capture"]
        method = ast.get_source_segment(self.source, method_node)
        assignments = [
            statement for statement in method_node.body
            if isinstance(statement, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "capture_passphrase" for target in statement.targets)
        ]
        submit_calls = [
            node for node in ast.walk(method_node)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_submit_capture_operation"
            and any(keyword.arg == "passphrase" for keyword in node.keywords)
        ]
        self.assertEqual(len(assignments), 1, "the optional passphrase should have one operation-wide initialization")
        self.assertTrue(submit_calls, "restore/clone submissions must keep the shared passphrase argument safe")
        self.assertLess(assignments[0].lineno, submit_calls[0].lineno)
        self.assertIn('capture_passphrase = ""', method)
        capture_mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('if operation_id != "capture_disk" or self.capture_format.get_selected() != 0:', capture_mode)
        self.assertIn('self.capture_passphrase.set_text("")', capture_mode)


    def test_capture_completion_refreshes_inventory_and_image_catalog(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        self.assertIn('status.get("operation_id") not in (None, operation_id)', status)
        self.assertIn('message = self.tr("capture_status_wrong_operation")', status)
        self.assertIn("self._capture_action_errors[operation_id] = message", status)
        terminal = status[status.index('if state in {"completed", "failed", "cancelled", "interrupted"}:'):]
        self.assertIn('if state == "completed":', terminal)
        self.assertIn('self.api.submit(\n                    "inventory"', terminal)
        self.assertIn("self._populate_capture_devices(response)", terminal)
        self.assertIn("self._capture_repository_changed(self.capture_repository, None)", terminal)

    def test_overview_uses_real_status_api(self):
        method = ast.get_source_segment(self.source, self.methods["_refresh_status"])
        self.assertIn('"status"', method)
        self.assertIn("_show_status", method)

    def test_inventory_uses_real_inventory_api_and_semantic_hierarchical_rows(self):
        method = ast.get_source_segment(self.source, self.methods["_refresh_inventory"])
        self.assertIn('"inventory"', method)
        flatten = ast.get_source_segment(self.source, self.methods["_flatten_devices"])
        self.assertIn('device.get("children")', flatten)
        render = ast.get_source_segment(self.source, self.methods["_show_inventory"])
        subtitle = ast.get_source_segment(self.source, self.methods["_inventory_device_subtitle"])
        append = ast.get_source_segment(self.source, self.methods["_append_inventory_device"])
        for field in ("type", "size_bytes", "model", "filesystem", "mountpoints"):
            self.assertIn(field, subtitle)
        self.assertIn("Adw.PreferencesGroup(", render)
        self.assertIn("Adw.StatusPage(", render)
        self.assertIn("Adw.ActionRow(", append)
        self.assertIn("device.get(\"children\")", append)
        self.assertIn("self._append_inventory_device(group, child, depth + 1)", append)
        self.assertNotIn("Gtk.Grid(", render)
        self.assertIn("_inventory_refresh_generation", method)
        self.assertIn("page_generation == self._page_generation", method)
        self.assertIn("generation != self._inventory_refresh_generation", render)

    def test_disk_capture_uses_inventory_and_privileged_operation_api(self):
        populate = ast.get_source_segment(self.source, self.methods["_populate_capture_devices"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        poll = ast.get_source_segment(self.source, self.methods["_poll_capture_status"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_disk_capture"])
        self.assertIn('"inventory"', self.source)
        self.assertIn('action = "capture_disk"', start)
        self.assertIn('action = "capture_partition"', start)
        self.assertIn('"local_operation_status"', poll)
        self.assertIn('"cancel_local_operation"', cancel)
        self.assertIn('self._flatten_devices(inventory.get("devices"))', populate)
        self.assertIn('d.get("type") == device_type', mode)
        self.assertIn("image_id", start)
        self.assertIn("image_format", start)
        self.assertIn("compression", start)
        self.assertIn("encrypt", start)
        page_select = ast.get_source_segment(self.source, self.methods["_select_page"])
        repository_change = ast.get_source_segment(self.source, self.methods["_capture_repository_changed"])
        self.assertIn("operations_page_generation = self._page_generation", page_select)
        self.assertIn("operations_page_generation == self._page_generation", page_select)
        self.assertIn("_capture_catalog_generation", repository_change)
        self.assertIn("generation == self._capture_catalog_generation", repository_change)
        self.assertIn('Gtk.StringList.new([self.tr("cap_loading_images")])', repository_change)

    def test_lvm_and_stratis_capture_use_filtered_inventory_devices(self):
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        flatten = ast.get_source_segment(self.source, self.methods["_flatten_logical_volumes"])
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        self.assertIn('"capture_logical_volume"', start)
        self.assertIn('"capture_stratis_filesystem"', start)
        self.assertIn('d.get("type") == "dm"', mode)
        self.assertIn('"xfs"', mode)
        self.assertIn('group.get("status") == "healthy"', flatten)
        self.assertIn('volume.get("snapshot")', flatten)
        self.assertIn('identity_counts.get(identity) != 1', flatten)

    def test_btrfs_capture_uses_absolute_paths_and_incremental_parent(self):
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('"capture_btrfs_subvolume"', start)
        self.assertIn('"receive_btrfs_subvolume"', start)
        self.assertIn("source_path", start)
        self.assertIn("target_directory", start)
        self.assertIn("parent_path", start)
        self.assertIn("startswith(\"/\")", start)
        self.assertIn('operation_id == "capture_btrfs_subvolume"', mode)
        self.assertIn('operation_id == "receive_btrfs_subvolume"', mode)
        self.assertIn('self.tr("cap_btrfs_subvolumes_manual")', mode)

    def test_btrfs_operations_preserve_selected_repository(self):
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        self.assertEqual(start.count('params["repository_id"] = selected_repository["id"]'), 6)
        self.assertIn('"capture_btrfs_subvolume"', start)
        self.assertIn('"receive_btrfs_subvolume"', start)

    def test_remote_job_actions_include_refresh_and_preserve_action_mapping(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        action = ast.get_source_segment(self.source, self.methods["_run_remote_job_action"])
        self.assertIn("self.tr('remote_job_actions')", page)
        self.assertIn('("status", "start", "refresh", "arm", "cancel", "stop", "reconcile")', action)
        self.assertIn('action in {"status", "refresh"}', action)

    def test_pxe_answer_publication_supports_scp_over_sshfs(self):
        page = ast.get_source_segment(self.source, self.methods["_show_server_status_page"])
        publisher = ast.get_source_segment(self.source, self.methods["_publish_pxe_answer"])
        self.assertIn('self.tr("scp_sshfs")', page)
        self.assertIn('("upload", "url", "repository", "scp")[source_index] if source_index < 4', publisher)
        self.assertIn('source in {"repository", "scp"}', publisher)
        self.assertIn('repository.get("provider") != "sshfs"', publisher)
        self.assertIn('"repository_id"', publisher)
        self.assertIn('"source_path"', publisher)

    def test_remote_job_import_supports_scp_over_sshfs(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        importer = ast.get_source_segment(self.source, self.methods["_import_remote_job"])
        self.assertIn("self.tr('remote_job_import_sources')", page)
        self.assertIn('"scp"', importer)
        self.assertIn('("upload", "url", "repository", "scp")[source_index] if source_index < 4', importer)
        self.assertIn('source in {"repository", "scp"}', importer)
        self.assertIn('repository.get("provider") != "sshfs"', importer)
        self.assertIn('"repository_id"', importer)
        self.assertIn('"source_path"', importer)

    def test_operations_repository_selector_supports_local_remote_and_s3(self):
        remote = ast.get_source_segment(self.source, self.methods["_populate_capture_repositories"])
        s3 = ast.get_source_segment(self.source, self.methods["_populate_capture_s3_repositories"])
        finish = ast.get_source_segment(self.source, self.methods["_finish_capture_repository_loading"])
        changed = ast.get_source_segment(self.source, self.methods["_capture_repository_changed"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('item.get("mounted") and item.get("verified")', remote)
        self.assertIn('self._capture_s3_repositories', s3)
        self.assertIn('{"id": None, "_kind": "local"}', finish)
        self.assertIn('{**item, "_kind": "s3"}', finish)
        self.assertIn('"repository_images"', changed)
        self.assertIn('self.capture_repository_label.set_visible(True)', mode)
        self.assertIn('self.tr("cap_image_repository")', self.source)
        self.assertIn('self.capture_repository.connect("notify::selected", self._capture_repository_changed)', self.source)

    def test_ddrescue_recovery_and_finalization_use_privileged_api(self):
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        self.assertIn('"recover_disk"', start)
        self.assertIn('"finalize_recovery"', start)
        self.assertIn('"retry_passes"', start)
        self.assertIn('"resume"', start)
        self.assertIn('operation_id == "recover_disk"', mode)
        self.assertIn('operation_id == "finalize_recovery"', mode)

    def test_every_shared_local_operation_has_a_gtk_and_api_implementation(self):
        catalog = ast.parse(Path("feclora/ui_catalog.py").read_text(encoding="utf-8"))
        operations_node = next(
            node for node in catalog.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "OPERATIONS" for target in node.targets)
        )
        operations = ast.literal_eval(operations_node.value)
        self.assertEqual(len(operations), 19)
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        for _label, action in operations:
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', self.source)
                self.assertIn(f'"{action}"', api_source)

    def test_all_migrated_operations_are_exposed_by_api_dispatch(self):
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        dispatch = api_source[api_source.index('    if action in {"capture_disk"'):]
        for action in ("capture_logical_volume", "capture_stratis_filesystem", "capture_btrfs_subvolume", "receive_btrfs_subvolume", "recover_disk", "finalize_recovery", "restore_disk", "restore_partition", "restore_logical_volume", "restore_stratis_filesystem", "clone_disk", "clone_disk_batch", "clone_partition", "build_recovery_iso", "build_deployment_bundle", "restore_proportional_disk", "capture_p2v", "execute_restore_profile"):
            self.assertIn('"' + action + '"', dispatch)

    def test_disk_capture_format_is_allowlisted_by_privileged_api(self):
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        self.assertIn('"image_format", "encrypt_passphrase"', api_source)

    def test_disk_capture_status_identity_mismatch_retries_original_operation(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        self.assertIn('status.get("operation_id") not in (None, operation_id)', status)
        self.assertIn('self.tr("capture_status_wrong_operation")', status)
        self.assertIn("self._poll_capture_status(operation_id, page_generation)", status)
        self.assertIn("self._capture_view_is_current(page_generation, operation_id)", status)

    def test_disk_capture_cancel_failure_allows_retry_without_resetting_operation(self):
        failed = ast.get_source_segment(self.source, self.methods["_capture_failed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_disk_capture"])
        self.assertIn("operation_id is not None", failed)
        self.assertIn('self.tr("cap_cancel_request_failed_prefix")', failed)
        self.assertIn("self.capture_cancel.set_sensitive(True)", failed)
        self.assertIn("self.capture_start.set_sensitive(True)", failed)
        self.assertIn("operation_id=operation_id", cancel)

    def test_disk_capture_polls_terminal_states_and_exposes_cancel(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        self.assertIn('"completed"', status)
        self.assertIn('"failed"', status)
        self.assertIn('"cancelled"', status)
        self.assertIn('"interrupted"', status)
        self.assertIn("GLib.timeout_add_seconds", status)
        self.assertIn('self.capture_cancel = Gtk.Button(label=self.tr("cap_request_cancel"))', self.source)
        self.assertIn('self.tr("cap_cancel_active"), self.capture_cancel', self.source)
    def test_image_page_inspects_browses_downloads_and_extracts_partition_images(self):
        self.assertIn('"inspect_image_layout"', self.source)
        self.assertIn('"browse_image"', self.source)
        self.assertIn('"verify_image"', self.source)
        self.assertIn('"extract_partition_image"', self.source)
        self.assertIn("base64.b64decode(encoded, validate=True)", self.source)
        self.assertIn("os.O_EXCL, 0o600", self.source)
        self.assertIn('os.fdopen(file_descriptor, "wb")', self.source)
        self.assertIn("self.image_layout", self.source)
        self.assertIn('"repository_images"', self.source)
        repository_loader = ast.get_source_segment(self.source, self.methods["_refresh_repositories"])
        self.assertIn("_repository_refresh_generation", repository_loader)
        self.assertIn("generation == self._repository_refresh_generation", repository_loader)
        repository_page = ast.get_source_segment(self.source, self.methods["_show_repositories_page"])
        self.assertIn("_repository_page_generation", repository_page)
        self.assertIn('self.image_session_id = result.get("session_id", "")', self.source)
        image_loader = ast.get_source_segment(self.source, self.methods["_load_image_catalog"])
        self.assertIn("_image_catalog_generation", image_loader)
        self.assertIn("generation == self._image_catalog_generation", image_loader)
        image_page = ast.get_source_segment(self.source, self.methods["_show_images_page"])
        self.assertIn("_image_page_generation", image_page)
        self.assertIn("self.image_catalog = []", image_page)
        self.assertIn("self.image_layout = None", image_page)
        self.assertIn("self.image_catalog = []", image_loader)
        self.assertIn('Gtk.StringList.new([self.tr("image_loading_images")])', image_loader)
        inspect = ast.get_source_segment(self.source, self.methods["_inspect_selected_image"])
        self.assertLess(inspect.index("_reset_image_layout()"), inspect.index("self.api.submit("))
        self.assertIn("catalog_generation = self._image_catalog_generation", inspect)
        self.assertIn("_show_image_layout(layout, image_id, repository_id, page_generation, window_generation, catalog_generation, request_generation)", inspect)
        browse = ast.get_source_segment(self.source, self.methods["_browse_selected_image"])
        self.assertIn("_image_browse_generation", browse)
        self.assertIn("catalog_generation == self._image_catalog_generation", browse)
        reset = ast.get_source_segment(self.source, self.methods["_reset_image_layout"])
        self.assertIn("_image_browse_generation", reset)
        partition_changed = ast.get_source_segment(self.source, self.methods["_image_partition_changed"])
        self.assertIn("_image_browse_generation", partition_changed)

    def test_image_browser_has_selectable_directory_and_file_entries(self):
        page = ast.get_source_segment(self.source, self.methods["_show_images_page"])
        render = ast.get_source_segment(self.source, self.methods["_show_image_directory"])
        activate = ast.get_source_segment(self.source, self.methods["_image_entry_activated"])
        self.assertIn("Gtk.ListBox()", page)
        self.assertIn('connect("row-activated", self._image_entry_activated)', page)
        self.assertIn("self.image_entry_list.append(row)", render)
        self.assertIn('if current_path != "/"', render)
        self.assertIn('parent_row.set_name("directory|" + parent_path)', render)
        self.assertIn("self.image_entry_list.append(parent_row)", render)
        self.assertIn('kind not in {"directory", "file"}', render)
        self.assertIn('self.image_browse_path.set_text(path)', activate)
        self.assertIn('self.image_download_path.set_text(path)', activate)
        self.assertIn('self._browse_selected_image(None)', activate)
        self.assertIn('self.tr("image_file_selected")', activate)

    def test_proportional_restore_requires_smaller_target_and_kernel_identities(self):
        self.assertIn('self.tr("cap_proportional_restore")', self.source)
        self.assertIn('"restore_proportional_disk"', self.source)
        self.assertIn('source_device.get("major_minor")', self.source)
        self.assertIn('target_device.get("major_minor")', self.source)
        self.assertIn('target_device["size_bytes"] >= source_device["size_bytes"]', self.source)

    def test_remote_job_selector_backing_rows_exclude_missing_identifiers(self):
        method = ast.get_source_segment(self.source, self.methods["_populate_remote_job_controls"])
        self.assertIn('isinstance(item.get("job_id"), str)', method)
        self.assertIn('item.get("job_id").strip()', method)
        self.assertIn('for item in self._remote_jobs', method)
        self.assertNotIn('if item.get("job_id")', method)

    def test_system_page_restores_gtk_configuration_service_and_certificate_details(self):
        page = ast.get_source_segment(self.source, self.methods["_show_system_page"])
        status = ast.get_source_segment(self.source, self.methods["_show_status"])
        self.assertIn("self.system_details_group = Adw.PreferencesGroup(", page)
        self.assertIn('status.get("server_configured")', status)
        self.assertIn('status.get("client_configured")', status)
        self.assertIn('status.get("services")', status)
        self.assertIn('status.get("certificate_status")', status)
        self.assertIn('Adw.ActionRow(title=name, subtitle=value)', status)

    def test_system_and_server_pages_render_service_certificate_and_pxe_status(self):
        self.assertIn('"pxe_service_status"', self.source)
        self.assertIn('"network_interfaces"', self.source)
        self.assertIn('status.get("certificate_status")', self.source)
        self.assertIn('def _show_system_page', self.source)
        self.assertIn('def _show_server_status_page', self.source)
        server_refresh = ast.get_source_segment(self.source, self.methods["_refresh_server_status"])
        server_part = ast.get_source_segment(self.source, self.methods["_server_status_part"])
        server_error = ast.get_source_segment(self.source, self.methods["_server_status_failed"])
        self.assertIn("_server_status_refresh_generation", server_refresh)
        self.assertIn("page_generation == self._server_status_page_generation", server_refresh)
        self.assertIn("generation != self._server_status_refresh_generation", server_part)
        self.assertIn("generation != self._server_status_refresh_generation", server_error)
        selected_server = ast.get_source_segment(self.source, self.methods["_selected_server_interface"])
        server_part = ast.get_source_segment(self.source, self.methods["_server_status_part"])
        self.assertIn("selected == 0", selected_server)
        self.assertIn("interfaces[selected - 1]", selected_server)
        self.assertIn('self.tr("server_select_active_interface")', server_part)

    def test_repository_page_lists_remote_and_s3_storage_state(self):
        self.assertIn('"remote_repositories"', self.source)
        self.assertIn('"s3_repositories"', self.source)
        self.assertIn('item.get("mounted")', self.source)
        self.assertIn('item.get("verified")', self.source)
        self.assertIn('item.get("read_only")', self.source)
        render = ast.get_source_segment(self.source, self.methods["_render_repositories"])
        self.assertIn("previous_key", render)
        self.assertIn("selected_index = next(", render)
        self.assertIn("self.repository_management.set_selected(selected_index)", render)
        repository_loader = ast.get_source_segment(self.source, self.methods["_refresh_repositories"])
        self.assertIn('self._repository_refresh_pending_parts = {"remote", "s3"}', repository_loader)
        self.assertIn('_populate_remote_repositories(response, refresh_generation=generation)', repository_loader)
        self.assertIn('_populate_s3_repositories(response, refresh_generation=generation)', repository_loader)
        remote_loaded = ast.get_source_segment(self.source, self.methods["_populate_remote_repositories"])
        s3_loaded = ast.get_source_segment(self.source, self.methods["_populate_s3_repositories"])
        self.assertIn('self._repository_refresh_part_loaded("remote", refresh_generation)', remote_loaded)
        self.assertIn('self._repository_refresh_part_loaded("s3", refresh_generation)', s3_loaded)
        loaded = ast.get_source_segment(self.source, self.methods["_repository_refresh_part_loaded"])
        self.assertIn("if not pending", loaded)
        self.assertIn("self._render_repositories()", loaded)

    def test_repository_and_p2v_actions_are_page_and_request_scoped(self):
        page = ast.get_source_segment(self.source, self.methods["_show_repositories_page"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_repositories"])
        submit = ast.get_source_segment(self.source, self.methods["_submit_repository_action"])
        done = ast.get_source_segment(self.source, self.methods["_repository_action_done"])
        failed = ast.get_source_segment(self.source, self.methods["_repository_action_failed"])
        p2v_submit = ast.get_source_segment(self.source, self.methods["_submit_p2v_operation"])
        p2v_done = ast.get_source_segment(self.source, self.methods["_p2v_operation_accepted"])
        self.assertIn("self._repository_window_page_generation = self._page_generation", page)
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("request_generation = self._repository_action_generation", submit)
        self.assertIn("self._repository_action_results.append(response)", done)
        self.assertIn("request_generation != self._repository_action_generation", failed)
        self.assertIn("request_generation = self._p2v_action_generation", p2v_submit)
        self.assertIn("self._p2v_operation_results[operation_id] = result", p2v_done)
        self.assertIn("window_generation != self._page_generation", p2v_done)

    def test_image_verification_download_and_extraction_callbacks_keep_identity(self):
        verify = ast.get_source_segment(self.source, self.methods["_verify_selected_image"])
        verified = ast.get_source_segment(self.source, self.methods["_show_image_verification"])
        inspect = ast.get_source_segment(self.source, self.methods["_inspect_selected_image"])
        inspected = ast.get_source_segment(self.source, self.methods["_show_image_layout"])
        download = ast.get_source_segment(self.source, self.methods["_save_image_download"])
        extract = ast.get_source_segment(self.source, self.methods["_extract_selected_partition"])
        accepted = ast.get_source_segment(self.source, self.methods["_image_extraction_accepted"])
        poll = ast.get_source_segment(self.source, self.methods["_poll_image_extraction"])
        status = ast.get_source_segment(self.source, self.methods["_show_image_extraction_status"])
        page = ast.get_source_segment(self.source, self.methods["_show_images_page"])
        self.assertIn("request_generation = self._image_verification_generation", verify)
        self.assertIn("self._image_verification_results[(repository_id, image_id)] = result", verified)
        self.assertIn("request_generation = self._image_inspection_generation", inspect)
        self.assertIn("self._image_inspection_results[(repository_id, image_id)] = layout", inspected)
        self.assertIn("self._image_repository_id() != repository_id", inspected)
        self.assertIn("self._image_download_results.append(str(destination))", download)
        self.assertIn("download_generation == self._image_download_generation", self.source)
        self.assertIn("request_generation = self._image_action_generation", extract)
        self.assertIn('self._image_operation_results[operation_id] = {"accepted": result, "status": None}', accepted)
        self.assertIn('{"operation_id": operation_id}', poll)
        self.assertIn('self._image_operation_results.setdefault(operation_id, {})["status"] = status', status)
        self.assertIn("_poll_image_extraction(pending_operation_id, page_generation, window_generation)", page)
        self.assertIn("not self._image_view_is_current(page_generation, window_generation)", status)

    def test_p2v_operations_are_polled_to_terminal_state_and_resumed(self):
        page = ast.get_source_segment(self.source, self.methods["_show_repositories_page"])
        accepted = ast.get_source_segment(self.source, self.methods["_p2v_operation_accepted"])
        poll = ast.get_source_segment(self.source, self.methods["_poll_p2v_operation"])
        loaded = ast.get_source_segment(self.source, self.methods["_p2v_operation_status_loaded"])
        failed = ast.get_source_segment(self.source, self.methods["_p2v_operation_status_failed"])
        self.assertIn("_latest_p2v_operation_id", page)
        self.assertIn("_poll_p2v_operation(", page)
        self.assertIn("self._latest_p2v_operation_id = operation_id", accepted)
        self.assertLess(accepted.index("self._latest_p2v_operation_id = operation_id"), accepted.index("if page_generation != self._repository_page_generation"))
        self.assertIn('"local_operation_status", {"operation_id": operation_id}', poll)
        self.assertIn('self._p2v_operation_results.setdefault(operation_id, {})["status"] = status', loaded)
        self.assertIn('{"completed", "failed", "cancelled", "interrupted"}', loaded)
        self.assertIn('if state == "completed":\n                self._refresh_repositories(None)', loaded)
        self.assertIn("self._p2v_view_is_current(page_generation, window_generation, operation_id)", loaded)
        self.assertIn("self._p2v_operation_errors[operation_id] = \"status: \" + str(error)", failed)

    def test_image_browse_failure_invalidates_session_without_failing_catalog(self):
        browse = ast.get_source_segment(self.source, self.methods["_browse_selected_image"])
        failed = ast.get_source_segment(self.source, self.methods["_image_browse_failed"])
        self.assertIn("self._image_browse_failed(error, page_generation, window_generation, catalog_generation, browse_generation)", browse)
        self.assertIn('self.image_session_id = ""', failed)
        self.assertIn('self.image_listing.set_text("")', failed)
        self.assertIn("browse_generation != self._image_browse_generation", failed)
        self.assertNotIn("image_catalog_stack.set_visible_child_name", failed)

    def test_image_download_errors_and_feedback_are_bound_to_exact_selection(self):
        download = ast.get_source_segment(self.source, self.methods["_download_selected_image_file"])
        failed = ast.get_source_segment(self.source, self.methods["_image_download_failed"])
        saved = ast.get_source_segment(self.source, self.methods["_save_image_download"])
        current = ast.get_source_segment(self.source, self.methods["_image_download_is_current"])
        self.assertIn("image_id = (self._selected_image() or {}).get(\"image_id\")", download)
        self.assertIn("repository_id = self._image_repository_id()", download)
        self.assertIn("self._image_download_failed(error", download)
        self.assertIn("self._image_download_is_current(", failed)
        self.assertIn("self._image_download_is_current(", saved)
        self.assertIn("self._image_repository_id() == repository_id", current)
        self.assertIn("(self._selected_image() or {}).get(\"image_id\") == image_id", current)

    def test_remote_jobs_uses_three_stage_review_before_job_creation(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        step = ast.get_source_segment(self.source, self.methods["_set_remote_job_wizard_step"])
        advance = ast.get_source_segment(self.source, self.methods["_advance_remote_job_wizard"])
        review = ast.get_source_segment(self.source, self.methods["_refresh_remote_job_review"])
        payload = ast.get_source_segment(self.source, self.methods["_remote_job_form_payload"])
        create = ast.get_source_segment(self.source, self.methods["_create_remote_job_from_form"])
        for key in ("remote_job_wizard_step1", "remote_job_wizard_step2", "remote_job_wizard_review",
                    "remote_job_wizard_back", "remote_job_wizard_next"):
            self.assertIn(f'self.tr("{key}")', page)
        self.assertIn("self.remote_job_wizard_groups[field_stage[name]].add(row)", page)
        self.assertIn("group.set_visible(index == step)", step)
        self.assertIn("self._refresh_remote_job_review()", step)
        self.assertIn("self._remote_job_form_payload(review=True)", advance)
        self.assertIn("or review", payload)
        self.assertIn("self._remote_job_form_payload(review=True)", review)
        self.assertIn("payload[\"authorized_clients\"]", review)
        self.assertIn("interactive local target selection", review)
        self.assertIn("DESTRUCTIVE:", review)
        self.assertIn('self.api.submit(\n            "create_deployment_job", {"job": job}', create)

    def test_remote_jobs_wizard_labels_exist_in_primary_catalogs(self):
        from feclora.ui_catalog import MESSAGES
        keys = {
            "remote_job_wizard_step1", "remote_job_wizard_step2",
            "remote_job_wizard_review", "remote_job_wizard_back",
            "remote_job_wizard_next", "remote_job_wizard_step_counter",
        }
        for language in ("en", "es", "ca"):
            self.assertTrue(keys.issubset(MESSAGES[language]))

    def test_remote_deployment_and_client_history_pages_use_persistent_api(self):
        for action in ('self.api.submit(', '"deployment_jobs"', "self._history_page(self.tr('remote_job_history_description')"):
            self.assertIn(action, self.source)
        self.assertIn('"journals", "journals"', self.source)
        remote_page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        self.assertIn("_remote_jobs_page_generation", remote_page)
        self.assertIn('self._remote_import_pending_parts = {"remote", "s3"}', remote_page)
        remote_loaded = ast.get_source_segment(self.source, self.methods["_remote_import_repository_part_loaded"])
        self.assertIn("if not pending", remote_loaded)
        self.assertIn("self._render_remote_import_repositories()", remote_loaded)
        self.assertIn('details.get("state")', self.source)
        history_page = ast.get_source_segment(self.source, self.methods["_history_page"])
        history_refresh = ast.get_source_segment(self.source, self.methods["_refresh_history"])
        self.assertIn("_history_page_generation", history_page)
        self.assertIn("_history_refresh_generation", history_refresh)
        self.assertIn("page_generation == self._page_generation", history_refresh)
        self.assertIn("generation == self._history_refresh_generation", history_refresh)

    def test_operation_log_and_ddrescue_history_use_persistent_api_records(self):
        self.assertIn('"local_operations"', self.source)
        self.assertIn('"cancel_local_operation"', self.source)
        profile_loader = ast.get_source_segment(self.source, self.methods["_load_restore_profiles_for_repository"])
        self.assertIn("_profile_repository_generation", profile_loader)
        self.assertIn("generation == self._profile_repository_generation", profile_loader)
        self.assertIn('operation_confirmation.get_text() != expected', self.source)
        self.assertIn('"recovery_jobs"', self.source)
        self.assertIn('details.get("destination_may_be_partial")', self.source)
        self.assertIn('item.get("unresolved_bytes")', self.source)
        self.assertIn('item.get("progress_percent")', self.source)
        operation_refresh = ast.get_source_segment(self.source, self.methods["_refresh_operation_log"])
        recovery_refresh = ast.get_source_segment(self.source, self.methods["_refresh_recovery_jobs"])
        self.assertIn("generation == self._operation_log_refresh_generation", operation_refresh)
        self.assertIn("page_generation == self._page_generation", operation_refresh)
        self.assertIn("generation == self._recovery_jobs_refresh_generation", recovery_refresh)
        self.assertIn("page_generation == self._page_generation", recovery_refresh)

    def test_operation_log_displays_each_inspection_error_in_current_page_group(self):
        page = ast.get_source_segment(self.source, self.methods["_show_operation_log_page"])
        render = ast.get_source_segment(self.source, self.methods["_show_operation_log"])
        self.assertIn('self.operation_log_inspection_group = Adw.PreferencesGroup(', page)
        self.assertIn('self.page_body.append(self.operation_log_inspection_group)', page)
        self.assertIn('response.get("inspection_errors")', render)
        self.assertIn('self.operation_log_inspection_group', render)
        self.assertIn('error_group.add(Adw.ActionRow(title=str(path), subtitle=str(reason)))', render)
        self.assertIn('self.tr("oplog_do_not_repeat")', render)

    def test_network_page_uses_active_profiles_and_validated_ipv4_checkpoint(self):
        for action in ('"network_connection_profiles"', '"network_interfaces"', '"apply_network_profile"'):
            self.assertIn(action, self.source)
        self.assertIn('ipaddress.IPv4Address(self.network_address.get_text().strip())', self.source)
        self.assertIn('"rollback_timeout": 120', self.source)
        self.assertIn('interface.get("interface") != profile.get("device")', self.source)
        profiles = ast.get_source_segment(self.source, self.methods["_populate_network_profiles"])
        interfaces = ast.get_source_segment(self.source, self.methods["_update_network_interface_options"])
        apply = ast.get_source_segment(self.source, self.methods["_apply_network_profile"])
        self.assertIn('self.tr("network_select_profile")', profiles)
        self.assertIn('self.tr("network_select_interface")', interfaces)
        self.assertIn("index - 1", interfaces)
        self.assertIn("profile_index == 0", apply)
        self.assertIn("interface_index == 0", apply)
        network_page = ast.get_source_segment(self.source, self.methods["_show_network_page"])
        applied = ast.get_source_segment(self.source, self.methods["_network_applied"])
        self.assertIn("_network_page_generation", network_page)
        self.assertIn("page_generation == self._network_page_generation", network_page)
        self.assertIn("current_generation == self._network_page_generation", applied)
        self.assertIn("self.network_active_profiles = []", network_page)
        self.assertIn("self.network_interfaces = []", network_page)
        self.assertIn("self.network_interface_records = []", applied)
        self.assertIn('Gtk.StringList.new([self.tr("network_profiles_loading")])', applied)

    def test_restore_profiles_are_bound_to_stable_disk_identity_and_single_use_confirmation(self):
        for action in ('"restore_profiles"', '"create_restore_profile"', '"execute_restore_profile"'):
            self.assertIn(action, self.source)
        self.assertIn('item.get("wwn") or item.get("serial")', self.source)
        self.assertIn('"target_wwn": target.get("wwn")', self.source)
        self.assertIn('"target_serial": target.get("serial")', self.source)
        self.assertIn('profile.get("consumed")', self.source)
        self.assertIn('self.profile_confirmation.get_text() != expected', self.source)
        self.assertIn('"cancel_local_operation"', self.source)

    def test_p2v_capture_uses_disk_inventory_and_qcow2_conversion_api(self):
        catalog = Path("feclora/ui_catalog.py").read_text(encoding="utf-8")
        self.assertIn('("Capturar disco virtual QCOW2 (P2V)", "capture_p2v")', catalog)
        self.assertIn('"capture_p2v"', self.source)
        self.assertIn('params = {"source": self.capture_devices[index]["path"], "image_id": image_id}', self.source)

    def test_batch_disk_clone_uses_inventory_selected_targets_and_exact_confirmation(self):
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        hint = ast.get_source_segment(self.source, self.methods["_update_capture_confirmation_hint"])
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        self.assertIn('"clone_disk_batch"', mode)
        self.assertIn('self.capture_batch_targets_row.set_visible(is_batch_clone)', mode)
        self.assertIn('phrase = "CLONE " + source + " TO " + ", ".join(targets)', hint)
        self.assertIn('available_targets = {str(item.get("path"))', start)
        self.assertIn('"targets": targets', start)
        self.assertIn('"clone_disk_batch"', start)

    def test_restore_and_clone_operations_use_inventory_images_and_exact_confirmation(self):
        self.assertIn('"images"', self.source)
        self.assertIn('"restore_disk"', self.source)
        self.assertIn('"restore_partition"', self.source)
        self.assertIn('"restore_logical_volume"', self.source)
        self.assertIn('"restore_stratis_filesystem"', self.source)
        self.assertIn('"clone_disk"', self.source)
        self.assertIn('"clone_partition"', self.source)
        self.assertIn('"build_recovery_iso"', self.source)
        self.assertIn('"build_deployment_bundle"', self.source)
        self.assertIn('target_wwn and not target_serial', self.source)
        self.assertIn('base_iso.lower().endswith(".iso")', self.source)
        self.assertIn('"remote_repositories"', self.source)
        self.assertIn('"repository_images"', self.source)
        self.assertIn('self.capture_repository.connect("notify::selected"', self.source)
        self.assertIn("self.capture_source_label.set_visible(source_visible)", self.source)
        self.assertIn('params["repository_id"] = selected_repository["id"]', self.source)
        self.assertIn('repository.get("mounted")', self.source)
        self.assertIn('repository.get("verified")', self.source)
        self.assertIn('json.loads(job_text)', self.source)
        self.assertIn("capture_bundle_name_label.set_visible(is_bundle)", self.source)
        self.assertIn("capture_deployment_job_label.set_visible(is_bundle)", self.source)
        self.assertIn('confirmation != expected', self.source)
        self.assertIn('image.get("image_type") != expected_type', self.source)

    def test_legacy_p2v_import_and_s3_export_are_available_in_gtk(self):
        self.assertIn('self.tr("repo_legacy_p2v")', self.source)
        self.assertIn('def _import_legacy_p2v', self.source)
        self.assertIn('def _export_legacy_p2v', self.source)
        self.assertIn('self._submit_p2v_operation("import_p2v"', self.source)
        self.assertIn('self._submit_p2v_operation("export_p2v_s3"', self.source)
        self.assertIn('"source_image_id": source_image_id', self.source)
        self.assertIn('"source_repository_id": sources[source_index - 1]["id"]', self.source)
        self.assertIn('params["destination_repository_id"]', self.source)
        self.assertIn('self.p2v_import_repository', self.source)
        self.assertIn('self.p2v_export_repository', self.source)
        self.assertIn('self.p2v_result.set_text', self.source)

    def test_pxe_answer_s3_repository_selector_includes_configured_s3_without_mount_flags(self):
        start = self.source.index("    def _pxe_answer_s3_repositories")
        end = self.source.index("    def _render_pxe_answer_repositories", start)
        method = self.source[start:end]
        self.assertIn('item for item in response.get("repositories", [])', method)
        self.assertIn('isinstance(item, dict) and item.get("id")', method)
        self.assertNotIn('item.get("mounted")', method)
        self.assertNotIn('item.get("verified")', method)
        pxe_loader = ast.get_source_segment(self.source, self.methods["_refresh_pxe_answer_repositories"])
        pxe_loaded = ast.get_source_segment(self.source, self.methods["_pxe_answer_repository_part_loaded"])
        self.assertIn('self._pxe_answer_pending_parts = {"remote", "s3"}', pxe_loader)
        self.assertIn("page_generation == self._server_status_page_generation", pxe_loader)
        self.assertIn("if not pending", pxe_loaded)
        self.assertIn("self._render_pxe_answer_repositories()", pxe_loaded)

    def test_repository_management_and_credential_controls_use_allowlisted_api(self):
        for action in (
            '"check": "check_s3_repository"',
            '"remove": "remove_s3_repository"',
            '"check": "check_remote_repository"',
            '"mount": "mount_remote_repository"',
            '"unmount": "unmount_remote_repository"',
            '"remove": "remove_remote_repository"',
            '"systemd_credentials"',
            'self._submit_repository_action("put_systemd_credential"',
            'self._submit_repository_action("remove_systemd_credential"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('mount_state != "unmounted"', self.source)
        self.assertIn('mount_state != "identity_verified"', self.source)
        self.assertIn('f"REMOVE {identifier}"', self.source)
        self.assertIn('credential_management', self.source)
        self.assertIn('repository_management_rows', self.source)
        self.assertIn('self.tr("repo_definition_loaded")', self.source)
        self.assertIn('self.remote_id.set_editable(False)', self.source)
        self.assertIn('self.s3_id.set_editable(False)', self.source)
        self.assertIn('self.remote_id.set_editable(True)', self.source)
        self.assertIn('self.s3_id.set_editable(True)', self.source)
        self.assertIn('action = "update_remote_repository" if existing else "add_remote_repository"', self.source)
        self.assertIn('action = "update_s3_repository" if existing else "add_s3_repository"', self.source)
        self.assertIn('self.s3_credential = Gtk.DropDown.new_from_strings([self.tr("repo_select_s3_credential")])', self.source)
        self.assertIn('def _populate_s3_credential_selector', self.source)
        self.assertIn('def _selected_s3_credential_id', self.source)
        self.assertIn('credential_id = self._selected_s3_credential_id()', self.source)
        self.assertIn('previous_id = self._selected_s3_credential_id()', self.source)
        self.assertIn('if item.get("id") == previous_id', self.source)
        self.assertIn('previous_path = (', self.source)
        self.assertIn('if item.get("path") == previous_path', self.source)
        self.assertIn('self._submit_repository_action(api_action', self.source)
        self.assertRegex(self.source, r"self\.api\.submit\(\s*action,\s*params")

    def test_server_bootstrap_tls_and_pxe_controls_use_existing_api_contracts(self):
        for action in (
            '"bootstrap_server"',
            '"renew_server_certificate"',
            '"rotate_server_keypair"',
            '"validate_pxe_profile"',
            '"start_pxe_services"',
            '"stop_pxe_services"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('"interface": selected.get("interface")', self.source)
        self.assertIn('"prefix_length": selected.get("prefix_length")', self.source)
        self.assertIn('"RENEW SERVER CERTIFICATE"', self.source)
        self.assertIn('"ROTATE SERVER TLS KEYPAIR"', self.source)
        self.assertIn('"authoritative_confirmed": self.pxe_authoritative.get_active()', self.source)
        self.assertIn('self.pxe_mode.connect("notify::selected", self._pxe_mode_changed)', self.source)
        self.assertIn('def _pxe_mode_changed(self, _widget: Gtk.DropDown', self.source)
        self.assertIn('self.pxe_pool_start_row, self.pxe_pool_end_row', self.source)
        self.assertIn('row.set_visible(isolated)', self.source)
        self.assertIn('self._pxe_profile = None', self.source)
        self.assertIn('self.pxe_start.set_sensitive(False)', self.source)
        self.assertIn('self._pxe_pending_profile = profile', self.source)
        invalidate = ast.get_source_segment(self.source, self.methods["_invalidate_pxe_validation"])
        mode_changed = ast.get_source_segment(self.source, self.methods["_pxe_mode_changed"])
        validate = ast.get_source_segment(self.source, self.methods["_validate_pxe_profile"])
        self.assertIn("_pxe_validation_generation", invalidate)
        self.assertIn("self._pxe_pending_profile = None", invalidate)
        self.assertIn("self._invalidate_pxe_validation()", mode_changed)
        self.assertIn("token=generation", validate)
        self.assertIn("window_generation = self._server_window_page_generation", validate)
        self.assertIn('self.pxe_authoritative.connect("toggled", self._pxe_inputs_changed)', self.source)
        self.assertIn('self.pxe_start.set_sensitive(False)', self.source)

    def test_pxe_answer_publication_revocation_and_age_workflows(self):
        for action in (
            '"publish_pxe_answer"',
            '"revoke_pxe_answer"',
            '"pxe_age_passphrase_status"',
            '"provide_pxe_age_passphrase"',
            '"export_server_age_recipients"',
            '"refresh_client_age_recipients"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('"source": source', self.source)
        self.assertIn('request["answer_base64"] = base64.b64encode(payload).decode("ascii")', self.source)
        self.assertIn('request["repository_id"]', self.source)
        self.assertIn('request["source_path"]', self.source)
        self.assertIn('self.pxe_answer_revoke_id.set_text(job_id)', self.source)
        publisher = ast.get_source_segment(self.source, self.methods["_pxe_answer_published"])
        revoker = ast.get_source_segment(self.source, self.methods["_pxe_answer_revoked"])
        self.assertIn("self._pxe_published_answer = result", publisher)
        self.assertIn("result.get(\"job_id\") or requested_job_id", publisher)
        self.assertIn("self._pxe_published_answer = None", revoker)
        self.assertIn('self.pxe_passphrase.set_visibility(False)', self.source)
        self.assertIn('self.pxe_passphrase.set_text("")', self.source)
        self.assertIn('self.pxe_passphrase.set_sensitive(False)', self.source)

    def test_remote_deployment_definition_import_and_lifecycle_actions(self):
        for action in (
            '"deployment_jobs"',
            '"remote_repositories"',
            '"s3_repositories"',
            '"create_deployment_job"',
            '"import_deployment_job"',
            '"deployment_service_status"',
            '"start_deployment_service"',
            '"arm_deployment_job"',
            '"cancel_deployment_job"',
            '"stop_deployment_service"',
            '"reconcile_deployment_job"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('f"ARM PHYSICAL MULTICAST {job_id}', self.source)
        self.assertIn('f"ARM MULTICAST {job_id}', self.source)
        self.assertIn('f"CANCEL {job_id}"', self.source)
        self.assertIn('f"RECONCILE {job_id}"', self.source)
        self.assertIn('job.get("interrupted") or job.get("job_state") != "created"', self.source)
        self.assertIn('def _stop_remote_job_after_status', self.source)
        self.assertIn('self.remote_job_json.get_buffer().set_text', self.source)

    def test_authenticated_client_inspection_start_and_status_workflows(self):
        for action in (
            '"network_interfaces"',
            '"inventory"',
            '"inspect_remote_job"',
            '"start_client_job"',
            '"client_job_status"',
        ):
            self.assertIn(action, self.source)
        self.assertIn('"network_interface": interface["interface"]', self.source)
        self.assertIn('"source_address": interface["address"]', self.source)
        self.assertIn('f"ERASE {target}"', self.source)
        self.assertIn('else f"READ {target}"', self.source)
        self.assertIn('self.client_confirmation.get_text()', self.source)
        self.assertIn('compression_values = tuple(value for _label, value in CLIENT_JOB_COMPRESSION)', self.source)
        self.assertIn('encryption_allowed = job.get("operation") == "save"', self.source)
        self.assertIn('self.client_encrypt.set_sensitive(encryption_allowed)', self.source)
        self.assertIn('igmp_allowed = job.get("transport") == "multicast" and job.get("operation") in {"restore", "clone"}', self.source)
        self.assertIn('self.client_igmp.set_sensitive(igmp_allowed)', self.source)
        self.assertIn('self.client_igmp.get_active()', self.source)
        self.assertIn('igmp_confirmed = (', self.source)
        self.assertIn('and job.get("operation") in {"restore", "clone"}', self.source)
        self.assertNotIn('antes de iniciar la restauración multicast', self.source)
        self.assertIn('job.get("transport") == "multicast" and job.get("operation") in {"restore", "clone"}', self.source)
        self.assertIn('self._client_logical_volumes', self.source)
        self.assertIn('self._client_eligible_targets', self.source)
        client_page = ast.get_source_segment(self.source, self.methods["_show_client_jobs_page"])
        inspection = ast.get_source_segment(self.source, self.methods["_inspect_client_job"])
        invalidation = ast.get_source_segment(self.source, self.methods["_invalidate_client_inspection"])
        self.assertIn("_client_page_generation", client_page)
        self.assertIn("self.client_server_host.connect(\"changed\", self._client_inputs_changed)", client_page)
        self.assertIn("generation == self._client_inspection_generation", inspection)
        self.assertIn("self._client_remote_inspection = None", invalidation)
        self.assertIn("self.client_target.set_selected(0)", invalidation)
        self.assertIn("self._invalidate_client_inspection()", self.source)

    def test_remote_repository_selector_handles_async_source_completion_order(self):
        self.assertIn('self._remote_import_remote_rows =', self.source)
        self.assertIn('self._remote_import_s3_rows =', self.source)
        self.assertIn('getattr(self, "_remote_import_remote_rows", []) + getattr(self, "_remote_import_s3_rows", [])', self.source)
        self.assertIn('def _update_client_inventory_summary', self.source)

    def test_remote_repository_provider_forms_cover_sshfs_nfs_and_smb(self):
        for token in (
            'Gtk.DropDown.new_from_strings(["SSHFS", "NFS", "SMB/CIFS"])',
            'self._remote_provider_changed(self.remote_provider)',
            'self.remote_identity.set_visible(provider == "sshfs")',
            'self.remote_credential.set_visible(provider == "smb")',
            '"provider": provider',
            '"credential_file": credential_file',
            '"identity_file": identity_file',
            '"known_hosts_file": known_hosts_file',
            'self._selected_remote_credential_path(self.remote_credential, "_remote_smb_credentials")',
        ):
            self.assertIn(token, self.source)
        self.assertIn("self.tr('repo_sshfs_credentials_required')", self.source)
        self.assertIn("self.tr('repo_smb_credentials_required')", self.source)
        self.assertIn('{"sshfs": 0, "nfs": 1, "smb": 2}', self.source)

    def test_server_administration_uses_libadwaita_preferences_groups(self):
        start = self.source.index("    def _show_server_status_page")
        end = self.source.index("\n    def ", start + 10)
        page = self.source[start:end]
        self.assertGreaterEqual(page.count("Adw.PreferencesGroup("), 4)
        for key in (
            "server_status", "server_identity_tls", "pxe_services",
            "unattended_pxe_answers", "age_encryption_recipients",
        ):
            self.assertIn(f'self.tr("{key}")', page)
        self.assertIn("def add_row(group: Adw.PreferencesGroup, title: str, widget: Gtk.Widget)", page)
        self.assertIn("row.add_suffix(widget)", page)
        self.assertIn("row.set_activatable_widget(widget)", page)
        self.assertIn('self.pxe_passphrase.set_visibility(False)', page)
        self.assertIn("self.pxe_start.set_sensitive(False)", page)
        self.assertIn('self._refresh_server_status(None)', page)
        for action in (
            'self._bootstrap_server',
            'self._renew_server_certificate',
            'self._rotate_server_keypair',
            'self._validate_pxe_profile',
            'self._start_pxe_services',
            'self._stop_pxe_services',
            'self._publish_pxe_answer',
            'self._revoke_pxe_answer',
            'self._export_server_age_recipients',
            'self._refresh_client_age_recipients',
            'self._submit_pxe_passphrase',
        ):
            self.assertIn(action, page)

    def test_server_and_pxe_page_labels_use_translation_catalog(self):
        page = ast.get_source_segment(self.source, self.methods["_show_server_status_page"])
        for key in (
            "server_admin_description", "server_status", "server_health", "querying_server",
            "summary", "privileged_api_status", "refresh", "server_identity_tls",
            "server_identity_description", "server_interface", "prepare_tls_identity",
            "renew_confirmation", "renew_certificate", "rotate_confirmation", "rotate_tls_key",
            "pxe_services", "pxe_description", "proxy_dhcp", "isolated_network", "network_mode",
            "dhcp_range_start", "dhcp_range_end", "lease_duration", "ipv4_gateway",
            "dns_server", "http_port", "client_limit", "max_duration",
            "dhcp_authoritative_confirm", "dhcp_authorization", "validate_profile",
            "preflight_no_changes", "start_pxe", "stop_pxe", "pxe_unvalidated",
            "unattended_pxe_answers", "pxe_answers_description", "answer_source",
            "deployment_job", "path_or_url", "publish_validate_pxe", "revoke_pxe_answer",
            "age_encryption_recipients", "age_description", "export_age_recipients",
            "client_inventory", "querying_age_request", "age_passphrase",
            "deliver_passphrase_worker",
        ):
            self.assertIn(f'self.tr("{key}")', page)

    def test_server_and_pxe_catalog_entries_cover_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "server_admin_description", "server_status", "server_health", "querying_server",
            "summary", "privileged_api_status", "refresh", "server_identity_tls",
            "server_identity_description", "server_interface", "prepare_tls_identity",
            "renew_confirmation", "renew_certificate", "rotate_confirmation", "rotate_tls_key",
            "pxe_services", "pxe_description", "proxy_dhcp", "isolated_network", "network_mode",
            "dhcp_range_start", "dhcp_range_end", "lease_duration", "ipv4_gateway",
            "dns_server", "http_port", "client_limit", "max_duration",
            "dhcp_authoritative_confirm", "dhcp_authorization", "validate_profile",
            "preflight_no_changes", "start_pxe", "stop_pxe", "pxe_unvalidated",
            "unattended_pxe_answers", "pxe_answers_description", "answer_source",
            "deployment_job", "path_or_url", "publish_validate_pxe", "revoke_pxe_answer",
            "age_encryption_recipients", "age_description", "export_age_recipients",
            "client_inventory", "querying_age_request", "age_passphrase",
            "deliver_passphrase_worker",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_system_refresh_retries_ignore_stale_results_and_surface_current_errors(self):
        from types import MethodType, SimpleNamespace
        requests = []
        shown = []
        errors = []
        def submit(action, **callbacks):
            requests.append((action, callbacks))
        fake = SimpleNamespace(
            _status_refresh_generation=0, _page_generation=2,
            api=SimpleNamespace(submit=submit),
            tr=lambda key: key,
            status_summary=SimpleNamespace(set_text=lambda value: None),
            _show_status=lambda status, generation, page: shown.append((status, generation, page)),
            _show_error=lambda error: errors.append(str(error)),
        )
        node = self.methods["_refresh_status"]
        namespace = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])), "<gtk-refresh-status>", "exec"), namespace)
        refresh = MethodType(namespace["_refresh_status"], fake)
        refresh(None)
        refresh(None)
        self.assertEqual([action for action, _callbacks in requests], ["status", "status"])
        old_callbacks = requests[0][1]
        new_callbacks = requests[1][1]
        old_callbacks["on_success"]({"hostname": "stale"})
        old_callbacks["on_error"](RuntimeError("stale backend failure"))
        self.assertEqual(shown, [])
        self.assertEqual(errors, [])
        new_callbacks["on_success"]({"hostname": "current"})
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0][0]["hostname"], "current")
        new_callbacks["on_error"](RuntimeError("current backend failure"))
        self.assertEqual(errors, ["current backend failure"])

    def test_history_refresh_discards_callbacks_after_page_replacement(self):
        from types import MethodType, SimpleNamespace
        captured = {}
        def submit(action, **kwargs):
            captured.update(action=action, **kwargs)
        fake = SimpleNamespace(
            _history_refresh_generation=0, _history_page_generation=4,
            _page_generation=4, api=SimpleNamespace(submit=submit),
            history_summary=SimpleNamespace(set_text=lambda value: None),
            tr=lambda key: key,
        )
        node = self.methods["_refresh_history"]
        namespace = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])), "<gtk-refresh-history>", "exec"), namespace)
        callback = MethodType(namespace["_refresh_history"], fake)
        callback("history_action", "records", lambda item: ())
        self.assertEqual(captured["action"], "history_action")
        fake._page_generation = 5
        self.assertIsNone(captured["on_success"]({}))
        self.assertIsNone(captured["on_error"](RuntimeError("stale")))

    def test_system_status_uses_libadwaita_preferences_rows(self):
        start = self.source.index("    def _show_system_page")
        end = self.source.index("    def _show_server_status_page", start)
        page = self.source[start:end]
        self.assertIn("Adw.PreferencesGroup(", page)
        self.assertIn('title=self.tr("system_status")', page)
        self.assertIn('status_row = Adw.ActionRow(title=self.tr("system_summary"))', page)
        self.assertIn("status_row.add_suffix(self.status_summary)", page)
        self.assertIn('refresh_row = Adw.ActionRow(title=self.tr("refresh_status"))', page)
        self.assertIn("refresh_row.set_activatable_widget(refresh)", page)
        self.assertIn("self._refresh_status(None)", page)
        refresh_status = ast.get_source_segment(self.source, self.methods["_refresh_status"])
        show_status = ast.get_source_segment(self.source, self.methods["_show_status"])
        select_page = ast.get_source_segment(self.source, self.methods["_select_page"])
        self.assertIn("_status_refresh_generation", refresh_status)
        self.assertIn("page_generation == self._page_generation", refresh_status)
        self.assertIn("generation != self._status_refresh_generation", show_status)
        self.assertIn("_page_generation", select_page)

    def test_image_catalog_uses_libadwaita_loading_empty_and_error_states(self):
        self.assertIn("self.image_catalog_stack = Gtk.Stack()", self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("image_no_disk_images")', self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("image_loading_catalog")', self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("image_catalog_load_error")', self.source)
        self.assertIn('self.image_catalog_stack.set_visible_child_name("loading")', self.source)
        self.assertIn('self.image_catalog_stack.set_visible_child_name("images" if self.image_catalog else "empty")', self.source)
        self.assertIn('self.image_catalog_stack.set_visible_child_name("error")', self.source)
        self.assertIn('self.image_select.set_model(Gtk.StringList.new(labels or []))', self.source)

    def test_network_configuration_uses_native_libadwaita_controls(self):
        page = ast.get_source_segment(self.source, self.methods["_show_network_page"])
        self.assertIn('Adw.PreferencesGroup(\n            title=self.tr("network_ipv4_group")', page)
        self.assertIn("def add_network_combo(title: str, labels: list[str]) -> Adw.ComboRow:", page)
        self.assertIn("def add_network_entry(title: str) -> Adw.EntryRow:", page)
        self.assertEqual(page.count("add_network_combo("), 4)
        self.assertEqual(page.count("add_network_entry("), 5)
        self.assertNotIn("Gtk.DropDown", page)
        self.assertNotIn("Gtk.Entry", page)
        self.assertIn("self.network_address_row = self.network_address", page)
        self.assertIn("self.network_dns_row = self.network_dns", page)
        self.assertIn("self._network_method_changed(self.network_method, None)", page)
        self.assertIn("for row in (self.network_address_row, self.network_prefix_row, self.network_gateway_row, self.network_dns_row):", self.source)
        self.assertIn("row.set_visible(manual)", self.source)

    def test_operation_and_recovery_histories_use_libadwaita_empty_states(self):
        self.assertIn("self.operation_log_stack = Gtk.Stack()", self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("oplog_empty")', self.source)
        self.assertIn('self.operation_log_stack.set_visible_child_name("records" if operations else "empty")', self.source)
        self.assertIn("self.recovery_jobs_stack = Gtk.Stack()", self.source)
        self.assertIn('Adw.StatusPage(\n            title=self.tr("recovery_empty")', self.source)
        self.assertIn('self.recovery_jobs_stack.set_visible_child_name("jobs" if jobs else "empty")', self.source)
        self.assertIn('self.operation_log_empty.set_title(self.tr("oplog_read_failed_title"))', self.source)
        self.assertIn('self.operation_log_empty.set_title(self.tr("oplog_no_records"))', self.source)
        self.assertIn('self.recovery_jobs_empty.set_title(self.tr("recovery_read_failed"))', self.source)
        self.assertIn('self.recovery_jobs_empty.set_title(self.tr("recovery_empty"))', self.source)

    def test_recovery_jobs_catalog_covers_three_locales(self):
        from feclora.ui_catalog import MESSAGES
        required = {"recovery_description", "recovery_status", "recovery_status_desc",
                    "recovery_querying", "recovery_jobs", "recovery_jobs_desc",
                    "recovery_inspection_errors", "recovery_inspection_desc",
                    "recovery_empty", "recovery_empty_desc", "recovery_reading",
                    "recovery_col_job", "recovery_col_state", "recovery_col_source",
                    "recovery_col_recovered", "recovery_col_pending", "recovery_col_progress",
                    "recovery_summary_count", "recovery_interrupted_hint",
                    "recovery_read_failed", "recovery_read_failed_desc"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_operation_cancel_failure_keeps_history_visible_and_allows_retry(self):
        failure = ast.get_source_segment(self.source, self.methods["_operation_log_failed"])
        self.assertIn("if operation_id is not None:", failure)
        self.assertIn('self.tr("oplog_cancel_retry")', failure)
        self.assertIn("return", failure[failure.index('self.tr("oplog_cancel_retry")'):])
        self.assertIn('self.tr("oplog_cancel_failed")', failure)
        self.assertLess(
            failure.index('self.tr("oplog_cancel_failed")'),
            failure.index('self.operation_log_stack.set_visible_child_name("empty")'),
        )

    def test_operation_log_disables_cancel_for_terminal_and_remote_operations(self):
        page = self.source[self.source.index("    def _show_operation_log_page"):self.source.index("    def _refresh_operation_log")]
        selection = ast.get_source_segment(self.source, self.methods["_operation_cancel_selection_changed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_selected_logged_operation"])
        self.assertIn('notify::selected', page)
        self.assertIn("cancel.set_sensitive(False)", page)
        self.assertIn('operation.get("state") in {"queued", "preflight", "running"}', selection)
        self.assertIn('operation.get("cancellable", True) is not False', selection)
        self.assertIn('operation.get("cancellable", True) is False', cancel)
        self.assertIn('self.tr("oplog_cannot_cancel")', cancel)

    def test_navigation_content_is_scrollable_for_full_operator_forms(self):
        self.assertIn("page_scroller = Gtk.ScrolledWindow()", self.source)
        self.assertIn("page_scroller.set_child(self.page_body)", self.source)

    def test_kiosk_window_is_fullscreen_and_not_decorated_or_closable(self):
        self.assertIn("self.window.fullscreen()", self.source)
        self.assertIn("self.window.set_decorated(False)", self.source)
        self.assertIn('self.window.connect("close-request"', self.source)


    def test_remote_job_and_deployment_histories_use_libadwaita_rows(self):
        start = self.source.index("    def _history_page")
        end = self.source.index("    def _show_remote_jobs_page", start)
        history = self.source[start:end]
        self.assertIn('title=self.tr("history_query")', history)
        self.assertIn('summary_row = Adw.ActionRow(title=self.tr("status")', history)
        self.assertIn('refresh_row.set_activatable_widget(refresh)', history)

        start = self.source.index("    def _show_remote_jobs_page")
        end = self.source.index("    def _show_deployments_page", start)
        remote = self.source[start:end]
        for key in ("remote_job_definition", "remote_job_import_definition", "remote_job_deployment_service"):
            self.assertIn(f"self.tr('{key}')", remote)
        self.assertIn("self.tr('remote_job_repository')", remote)
        self.assertIn("self.tr('remote_job_select_repository')", remote)
        self.assertIn("job_row.set_activatable_widget(self.remote_job_select)", remote)
        self.assertIn("confirmation_row.set_activatable_widget(self.remote_job_confirmation)", remote)
        self.assertIn('"deployment_jobs"', remote)
        self.assertIn('"remote_repositories"', remote)
        self.assertIn('"s3_repositories"', remote)

    def test_client_job_history_uses_libadwaita_rows_without_changing_client_actions(self):
        start = self.source.index("    def _show_client_jobs_page")
        end = self.source.index("    def _show_client_job_rows", start)
        page = self.source[start:end]
        self.assertIn('title=self.tr("client_history_title")', page)
        self.assertIn("client_refresh_row.set_activatable_widget(refresh)", page)
        for callback in ("self._inspect_client_job", "self._start_client_job", "self._refresh_client_job_status"):
            self.assertIn(callback, page)
        self.assertIn('"network_interfaces"', page)
        self.assertIn('"inventory"', page)


    def test_local_operations_use_semantic_libadwaita_groups(self):
        start = self.source.index('elif page_id == "operations":')
        end = self.source.index('        else:\n            self.page_description.set_text(self.tr("screen_not_migrated"))', start)
        page = self.source[start:end]
        for title in (
            'self.tr("cap_summary_group")',
            'self.tr("cap_source_target_image")',
            'self.tr("cap_confirmation_generation")',
            'self.tr("cap_btrfs")',
            'self.tr("cap_format_protection")',
            'self.tr("cap_ddrescue")',
            'self.tr("cap_execution_tracking")',
        ):
            self.assertIn(title, page)
        for widget in (
            "self.capture_kind", "self.capture_source", "self.capture_target",
            "self.capture_image_select", "self.capture_confirmation",
            "self.capture_repository", "self.capture_passphrase",
            "self.capture_btrfs_source", "self.capture_btrfs_target",
            "self.capture_retry", "self.capture_resume", "self.capture_start",
            "self.capture_cancel", "self.capture_progress", "self.capture_result",
        ):
            self.assertIn(widget, page)
        for callback in ("self._capture_mode_changed", "self._start_disk_capture", "self._cancel_disk_capture"):
            self.assertIn(callback, page)
        self.assertIn('self.capture_confirmation.set_placeholder_text(self.tr("cap_erase_build_hint"))', page)
        hint = ast.get_source_segment(self.source, self.methods["_update_capture_confirmation_hint"])
        self.assertIn('self.capture_target.connect("notify::selected", self._update_capture_confirmation_hint)', page)
        self.assertIn('self.capture_image_select.connect("notify::selected", self._update_capture_confirmation_hint)', page)
        self.assertIn("self._update_capture_image_options()", self.source)
        self.assertIn('"restore_stratis_filesystem": "stratis_filesystem"', self.source)
        self.assertIn('"restore_proportional_disk": "disk"', self.source)
        self.assertIn('operation_id = self._selected_capture_operation_id()', self.source)
        self.assertIn('item.get("image_type") == expected_type', self.source)
        self.assertIn("self.capture_selectable_images[image_index]", self.source)
        self.assertNotIn('len(getattr(self, "capture_images", []))', self.source)
        self.assertNotIn('image = self.capture_images[image_index]', self.source)
        self.assertIn('phrase = "ERASE " + target', hint)
        self.assertIn('phrase += " FROM " + source', hint)
        self.assertIn('phrase = "BUILD " + str(images[index].get("image_id") or "")', hint)
        self.assertIn('self.capture_passphrase = Gtk.PasswordEntry()', page)
        self.assertIn("self.capture_btrfs_source_row.set_visible(is_btrfs_capture)", self.source)
        self.assertIn("self.capture_retry_row.set_visible(is_recovery)", self.source)
        self.assertIn('self.capture_retry = Gtk.DropDown.new_from_strings(["3"])', self.source)
        self.assertIn('"retry_passes": 3', self.source)
        self.assertNotIn('"retry_passes": self.capture_retry.get_selected()', self.source)
        self.assertIn("self.capture_image_id_label.set_title(", self.source)
        self.assertIn("image_id_visible = not (is_restore or is_clone or is_image_build or is_finalize)", self.source)
        self.assertIn("self.capture_image_id.set_visible(image_id_visible)", self.source)

    def test_repository_controls_use_semantic_libadwaita_groups(self):
        start = self.source.index("    def _show_repositories_page")
        end = self.source.index("    def _refresh_repositories", start)
        page = self.source[start:end]
        for key in (
            "repo_status", "repo_legacy_p2v", "repo_management",
            "repo_remote_types", "repo_s3_repositories", "repo_systemd_credentials",
        ):
            self.assertIn(f'self.tr("{key}")', page)
        for widget in (
            "self.remote_provider", "self.remote_identity", "self.remote_known_hosts",
            "self.remote_credential", "self.s3_credential", "self.credential_source",
            "self.repository_confirmation", "self.credential_confirmation",
        ):
            self.assertIn("add_row(", page)
            self.assertIn(widget, page)
        for callback in (
            "self._refresh_repositories", "self._run_repository_action",
            "self._save_ssh_repository", "self._save_s3_repository",
            "self._import_repository_credential", "self._remove_repository_credential",
            "self._remote_provider_changed",
        ):
            self.assertIn(callback, page)
        self.assertIn('self.remote_credential.set_visible(provider == "smb")', self.source)
        self.assertIn('self.remote_identity.set_visible(provider == "sshfs")', self.source)

    def test_repository_catalog_covers_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {"repo_description", "repo_status", "repo_querying", "repo_inventory",
                    "repo_legacy_p2v", "repo_management", "repo_remote_types",
                    "repo_s3_repositories", "repo_systemd_credentials", "repo_remove_phrase",
                    "repo_save_sshfs", "repo_save_s3", "repo_remove_credential",
                    "repo_s3_required_fields", "remote_job_scp_sshfs_required",
                    "remote_job_select_valid_source", "repo_definition_loaded",
                    "repo_remove_confirmation_prefix", "repo_action_running",
                    "repo_definition_saving", "repo_summary_count",
                    "repo_select_repository", "repo_select_credential", "repo_select_s3_credential",
                    "remote_job_armed_confirmation", "remote_job_confirmation",
                    "remote_job_interrupted_confirmation", "remote_job_action_running",
                    "remote_job_action_start_service", "remote_job_action_status",
                    "remote_job_action_arm", "remote_job_action_cancel",
                    "remote_job_action_reconcile", "remote_job_action_stop"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_overview_uses_semantic_libadwaita_status_groups(self):
        start = self.source.index('        if page_id == "overview":')
        end = self.source.index('        elif page_id == "inventory":', start)
        page = self.source[start:end]
        for title in (
            'self.tr("system_identity")',
            'title=self.tr("feclora_configuration")',
            'title=self.tr("system_services")',
            'title=self.tr("actions")',
        ):
            self.assertIn(title, page)
            self.assertIn("Adw.PreferencesGroup(", page)
        for widget in ("self.status_summary", "self.overview_configuration", "self.overview_services"):
            self.assertIn(widget, page)
        self.assertIn("refresh_row.set_activatable_widget(refresh)", page)
        self.assertIn('"status"', self.source)
        status_start = self.source.index("    def _show_status")
        status_end = self.source.index("    @staticmethod", status_start)
        status_callback = self.source[status_start:status_end]
        self.assertIn("self.overview_configuration.set_text(", status_callback)
        self.assertIn("self.overview_services.set_text(", status_callback)
        self.assertIn("server_configured", status_callback)
        self.assertIn("client_configured", status_callback)

    def test_images_page_uses_semantic_libadwaita_groups(self):
        start = self.source.index("    def _show_images_page")
        end = self.source.index("    def _populate_image_repositories", start)
        page = self.source[start:end]
        for key in (
            "image_catalog_group",
            "image_inspection_group",
            "image_browse_group",
            "image_extraction_group",
            "image_result_activity",
        ):
            self.assertIn(f'title=self.tr("{key}")', page)
            self.assertIn("Adw.PreferencesGroup(", page)
        self.assertIn("def add_image_row(", page)
        self.assertIn("row.add_suffix(widget)", page)
        self.assertIn("row.set_activatable_widget(widget)", page)
        for widget in (
            "self.image_repository", "self.image_select", "self.image_partition",
            "self.image_browse_path", "self.image_download_path", "self.image_cancel",
        ):
            self.assertIn(widget, page)
        for callback in (
            "self._inspect_selected_image", "self._verify_selected_image",
            "self._browse_selected_image", "self._download_selected_image_file",
            "self._extract_selected_partition", "self._cancel_image_extraction",
        ):
            self.assertIn(callback, page)
        for state in ('"images"', '"empty"', '"loading"', '"error"'):
            self.assertIn(state, page)
        self.assertIn('"remote_repositories"', page)

    def test_images_page_includes_verified_file_and_s3_repositories(self):
        self.assertIn('"remote_repositories"', self.source)
        self.assertIn("self._populate_image_repositories(result)", self.source)
        self.assertIn('"s3_repositories",', self.source)
        self.assertIn("self._populate_image_s3_repositories(result)", self.source)
        self.assertIn('item.get("mounted") and item.get("verified")', self.source)
        self.assertIn('"_repository_kind": "remote"', self.source)
        self.assertIn('"_repository_kind": "s3"', self.source)
        self.assertIn('if repository and repository.get("read_only")', self.source)
        self.assertIn('repository.get("_repository_kind") == "remote"', self.source)
        self.assertIn("if index > 0 and index - 1 < len(getattr(self, \"image_repositories\", [])):", self.source)
        self.assertIn('not repository.get("mounted") or not repository.get("verified")', self.source)

    def test_remote_job_definition_create_and_import_callbacks_are_page_scoped(self):
        create = ast.get_source_segment(self.source, self.methods["_create_remote_job"])
        imported = ast.get_source_segment(self.source, self.methods["_import_remote_job"])
        imported_done = ast.get_source_segment(self.source, self.methods["_remote_job_imported"])
        self.assertIn("page_generation = self._remote_jobs_page_generation", create)
        self.assertIn("_remote_job_action_done(", create)
        self.assertIn("page_generation = self._remote_jobs_page_generation", imported)
        self.assertIn("_remote_job_imported(result, generation)", imported)
        self.assertIn("self._remote_job_import_result = result", imported_done)
        self.assertIn("page_generation != self._remote_jobs_page_generation", imported_done)


    def test_remote_job_actions_are_bound_to_page_and_selected_job(self):
        context = ast.get_source_segment(self.source, self.methods["_remote_job_context_is_current"])
        stop = ast.get_source_segment(self.source, self.methods["_stop_remote_job_after_status"])
        submit = ast.get_source_segment(self.source, self.methods["_submit_remote_job_action"])
        done = ast.get_source_segment(self.source, self.methods["_remote_job_action_done"])
        failed = ast.get_source_segment(self.source, self.methods["_remote_job_action_failed"])
        self.assertIn("page_generation != self._remote_jobs_page_generation", context)
        self.assertIn('str(jobs[selected - 1].get("job_id") or "") == job_id', context)
        self.assertIn("_remote_job_context_is_current(page_generation, job_id)", stop)
        self.assertIn("self._submit_remote_job_action(\"stop_deployment_service\"", stop)
        self.assertIn("on_success=lambda result: self._remote_job_action_done", submit)
        self.assertIn("self._remote_job_action_results", done)
        self.assertIn("_remote_job_context_is_current(page_generation, job_id)", done)
        self.assertIn("_remote_job_context_is_current(page_generation, job_id)", failed)
        self.assertIn("self._remote_job_context_is_current(generation, job_id)", done)


    def test_server_and_pxe_action_callbacks_are_page_guarded(self):
        server_done = ast.get_source_segment(self.source, self.methods["_server_action_done"])
        server_failed = ast.get_source_segment(self.source, self.methods["_server_action_failed"])
        pxe_done = ast.get_source_segment(self.source, self.methods["_pxe_action_done"])
        pxe_failed = ast.get_source_segment(self.source, self.methods["_pxe_action_failed"])
        for callback in (server_done, server_failed, pxe_done, pxe_failed):
            self.assertIn("page_generation != self._server_status_page_generation", callback)
        self.assertIn("self._server_action_result = result", server_done)
        self.assertIn("self._server_action_results.append(result)", server_done)
        self.assertIn("self._pxe_action_result = result", pxe_done)
        self.assertIn("self._pxe_action_results.append(result)", pxe_done)
        for action in ("bootstrap_server", "renew_server_certificate", "rotate_server_keypair",
                       "start_pxe_services", "stop_pxe_services"):
            self.assertIn(f'"{action}"', self.source)
        self.assertIn("window_generation = self._server_window_page_generation", self.source)
        self.assertIn("window == self._page_generation", self.source)


    def test_network_actions_bind_both_navigation_and_request_generations(self):
        page = ast.get_source_segment(self.source, self.methods["_show_network_page"])
        apply = ast.get_source_segment(self.source, self.methods["_apply_network_profile"])
        applied = ast.get_source_segment(self.source, self.methods["_network_applied"])
        failed = ast.get_source_segment(self.source, self.methods["_network_failed"])
        self.assertIn("window_generation = self._page_generation", page)
        self.assertIn("window_generation == self._page_generation", page)
        self.assertIn("apply_generation = self._network_apply_generation", apply)
        self.assertIn("request == self._network_apply_generation", apply)
        self.assertIn("apply_generation != getattr(self, \"_network_apply_generation\", None)", applied)
        self.assertIn("window_generation != self._page_generation", failed)
        self.assertIn("current_window_generation = self._page_generation", applied)
        self.assertIn("current_window_generation == self._page_generation", applied)

    def test_tls_and_pxe_callbacks_capture_submission_context(self):
        server_page = ast.get_source_segment(self.source, self.methods["_show_server_status_page"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_server_status"])
        renew = ast.get_source_segment(self.source, self.methods["_renew_server_certificate"])
        rotate = ast.get_source_segment(self.source, self.methods["_rotate_server_keypair"])
        validate = ast.get_source_segment(self.source, self.methods["_validate_pxe_profile"])
        validated = ast.get_source_segment(self.source, self.methods["_pxe_profile_validated"])
        start = ast.get_source_segment(self.source, self.methods["_start_pxe_services"])
        stop = ast.get_source_segment(self.source, self.methods["_stop_pxe_services"])
        self.assertIn("self._server_window_page_generation = self._page_generation", server_page)
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("window_generation = self._server_window_page_generation", renew)
        self.assertIn("window_generation = self._server_window_page_generation", rotate)
        self.assertIn("snapshot=dict(profile)", validate)
        self.assertIn("self._pxe_profile = profile", validated)
        self.assertIn("window_generation != self._page_generation", validated)
        self.assertIn("profile = dict(self._pxe_profile)", start)
        self.assertIn("window_generation = self._server_window_page_generation", stop)
        self.assertIn("self._pxe_action_done(result, page, window)", stop)
        self.assertIn("window_generation = self._server_window_page_generation", stop)

    def test_server_and_pxe_refresh_callbacks_reject_navigation_staleness(self):
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_server_status"])
        pxe_repositories = ast.get_source_segment(self.source, self.methods["_refresh_pxe_answer_repositories"])
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("self._server_status_failed(error, generation)", refresh)
        self.assertIn("window_generation == self._page_generation", pxe_repositories)

    def test_pxe_answer_publish_and_revoke_callbacks_keep_job_identity(self):
        publish = ast.get_source_segment(self.source, self.methods["_publish_pxe_answer"])
        published = ast.get_source_segment(self.source, self.methods["_pxe_answer_published"])
        revoke = ast.get_source_segment(self.source, self.methods["_revoke_pxe_answer"])
        revoked = ast.get_source_segment(self.source, self.methods["_pxe_answer_revoked"])
        self.assertIn("request_generation = self._pxe_answer_action_generation", publish)
        self.assertIn("requested_job_id", published)
        self.assertIn('self._pxe_answer_action_results["publish:" + requested_job_id]', published)
        self.assertIn('{"job_id": job_id}', revoke)
        self.assertIn('self._pxe_answer_action_results["revoke:" + job_id]', revoked)
        self.assertIn('self.pxe_answer_revoke_id.get_text().strip() != job_id', revoked)

    def test_age_passphrase_status_and_secret_submission_are_page_scoped(self):
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_pxe_passphrase_status"])
        loaded = ast.get_source_segment(self.source, self.methods["_pxe_passphrase_status_loaded"])
        submit = ast.get_source_segment(self.source, self.methods["_submit_pxe_passphrase"])
        accepted = ast.get_source_segment(self.source, self.methods["_pxe_passphrase_submitted"])
        failed = ast.get_source_segment(self.source, self.methods["_pxe_passphrase_submit_failed"])
        self.assertIn("request_generation = self._pxe_passphrase_status_generation", refresh)
        self.assertIn("window_generation != self._page_generation", loaded)
        self.assertIn('{"passphrase": passphrase}', submit)
        self.assertIn("request_generation = self._pxe_passphrase_submit_generation", submit)
        self.assertIn("window_generation != self._page_generation", accepted)
        self.assertIn("self.pxe_passphrase.set_text(\"\")", accepted)
        self.assertIn("window_generation != self._page_generation", failed)
        self.assertIn('self.tr("pxe_age_worker_waiting")', loaded)
        self.assertIn('self.tr("pxe_age_phrase_delivered")', loaded)
        self.assertIn('self.tr("pxe_age_no_pending")', loaded)
        self.assertIn('self.tr("pxe_age_status_querying")', refresh)
        self.assertIn('self.tr("pxe_age_phrase_required")', submit)
        self.assertIn('self.tr("pxe_age_delivery_failed_prefix")', failed)
        self.assertIn('self.tr("pxe_age_status_failed_prefix")', self.source)
        self.assertIn('self.tr("server_status_failed_prefix")', self.source)

    def test_age_recipient_actions_use_server_page_callbacks(self):
        export = ast.get_source_segment(self.source, self.methods["_export_server_age_recipients"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_client_age_recipients"])
        self.assertIn("page_generation = self._server_status_page_generation", export)
        self.assertIn("self._server_action_done(result, page, window)", export)
        self.assertIn("page_generation = self._server_status_page_generation", refresh)
        self.assertIn("self._server_action_done(result, page, window)", refresh)

    def test_client_action_callbacks_preserve_results_and_reject_stale_views(self):
        start = self.source.index("    def _start_client_job")
        end = self.source.index("    def _show_client_job_rows", start)
        callbacks = self.source[start:end]
        self.assertIn("inspection_generation = self._client_inspection_generation", callbacks)
        self.assertIn("page_generation != self._client_page_generation", callbacks)
        self.assertIn("self._client_remote_job_results", callbacks)
        self.assertIn("status_generation != self._client_status_generation", callbacks)
        self.assertIn("current_job.get(\"job_id\")", callbacks)
        self.assertIn("on_success=lambda result: self._client_job_started", callbacks)
        self.assertIn("on_error=lambda error: self._client_job_failed", callbacks)


    def test_client_inventory_callbacks_reject_detached_page_results(self):
        page = ast.get_source_segment(self.source, self.methods["_show_client_jobs_page"])
        interfaces = ast.get_source_segment(self.source, self.methods["_populate_client_interfaces"])
        inventory = ast.get_source_segment(self.source, self.methods["_populate_client_inventory"])
        self.assertIn("window_generation = self._page_generation", page)
        self.assertIn("window_generation == self._page_generation", page)
        self.assertIn("window_generation != self._page_generation", interfaces)
        self.assertIn("window_generation != self._page_generation", inventory)

    def test_pxe_repository_callbacks_reject_detached_page_results(self):
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_pxe_answer_repositories"])
        s3 = ast.get_source_segment(self.source, self.methods["_pxe_answer_s3_repositories"])
        remote = ast.get_source_segment(self.source, self.methods["_pxe_answer_remote_repositories"])
        error = ast.get_source_segment(self.source, self.methods["_pxe_answer_repository_error"])
        self.assertIn("window_generation == self._page_generation", refresh)
        self.assertIn("window_generation != self._page_generation", s3)
        self.assertIn("window_generation != self._page_generation", remote)
        self.assertIn("window_generation != self._page_generation", error)

    def test_client_job_history_refresh_rejects_older_responses(self):
        page = ast.get_source_segment(self.source, self.methods["_show_client_jobs_page"])
        refresh = ast.get_source_segment(self.source, self.methods["_refresh_client_job_history"])
        self.assertIn('refresh.connect("clicked", self._refresh_client_job_history)', page)
        self.assertIn("self._refresh_client_job_history()", page)
        self.assertIn("self._client_history_generation", refresh)
        self.assertIn("request_generation == self._client_history_generation", refresh)
        self.assertIn("page_generation == self._client_page_generation", refresh)
        self.assertIn('"deployment_jobs"', refresh)

    def test_client_job_controls_use_semantic_libadwaita_groups(self):
        start = self.source.index("    def _show_client_jobs_page")
        end = self.source.index("    def _show_client_job_rows", start)
        page = self.source[start:end]
        for title in (
            'self.tr("client_connection_group")',
            'self.tr("client_local_target")',
            'self.tr("client_transfer_protection")',
            'self.tr("client_execution_tracking")',
        ):
            self.assertIn(f"title={title}", page)
        for widget in (
            "self.client_server_host", "self.client_job_id", "self.client_interface",
            "self.client_target", "self.client_compression", "self.client_encrypt",
            "self.client_igmp", "self.client_confirmation",
        ):
            self.assertIn(f"row.add_suffix({widget})", page)
        for callback in (
            "self._inspect_client_job", "self._start_client_job",
            "self._refresh_client_job_status", "self._update_client_confirmation",
        ):
            self.assertIn(callback, page)
        self.assertIn('self.client_confirmation.set_placeholder_text(self.tr("client_confirmation_hint"))', page)
        self.assertIn('"network_interfaces"', page)
        self.assertIn('"inventory"', page)


    def test_raw_disk_capture_supports_one_shot_age_passphrase_delivery(self):
        self.assertIn("self.capture_passphrase = Gtk.PasswordEntry()", self.source)
        self.assertIn('"provide_capture_passphrase"', self.source)
        self.assertIn('params["encrypt_passphrase"] = True', self.source)
        self.assertIn("self.capture_passphrase.set_text(\"\")", self.source)
        self.assertIn("self._capture_passphrase_failed", self.source)

    def test_capture_failure_is_page_and_request_scoped(self):
        start = self.source.index("    def _capture_failed")
        end = self.source.index("    def _refresh_status", start)
        callback = self.source[start:end]
        self.assertIn("self._capture_action_errors[key] = str(error)", callback)
        self.assertIn("page_generation != self._page_generation", self.source)
        self.assertIn("request_generation != getattr(self, \"_capture_request_generation\", None)", callback)
        self.assertIn('self.capture_passphrase.set_text("")', callback)
        self.assertIn("self.capture_cancel.set_sensitive(False)", callback)

    def test_local_operation_callbacks_keep_identity_and_secret_per_request(self):
        submit = self.source[self.source.index("    def _submit_capture_operation"):self.source.index("    def _capture_view_is_current")]
        accepted = self.source[self.source.index("    def _capture_accepted"):self.source.index("    def _capture_passphrase_delivered")]
        poll = ast.get_source_segment(self.source, self.methods["_poll_capture_status"])
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        page = self.source[self.source.index('elif page_id == "operations":'):self.source.index('        else:\n            self.page_description.set_text(self.tr("screen_not_migrated"))', self.source.index('elif page_id == "operations":'))]
        self.assertIn("passphrase: str = ", submit)
        self.assertIn("request_generation", submit)
        self.assertIn("page_generation", submit)
        self.assertIn('self._local_operation_results[operation_id]', accepted)
        self.assertIn('"passphrase": passphrase', accepted)
        self.assertIn("lambda status: self._show_capture_status(status, operation_id, page_generation)", poll)
        self.assertIn("self._capture_view_is_current(page_generation, operation_id)", status)
        self.assertIn("self._poll_capture_status(active_operation_id, operations_page_generation)", page)

    def test_p2v_and_image_status_reject_mismatched_operation_ids_and_retry(self):
        p2v = ast.get_source_segment(self.source, self.methods["_p2v_operation_status_loaded"])
        image = ast.get_source_segment(self.source, self.methods["_show_image_extraction_status"])
        for callback, poller in ((p2v, "_poll_p2v_operation"), (image, "_poll_image_extraction")):
            self.assertIn('status.get("operation_id") not in (None, operation_id)', callback)
            self.assertIn("self.tr('p2v_retrying')" if poller == "_poll_p2v_operation" else 'self.tr("image_status_mismatch")', callback)
            self.assertIn(poller, callback)
        self.assertEqual(p2v.count('status.get("operation_id") not in (None, operation_id)'), 1)
        self.assertLess(p2v.index('status.get("operation_id") not in'), p2v.index('["status"] = status'))
        self.assertLess(image.index('status.get("operation_id") not in'), image.index('["status"] = status'))

    def test_local_operation_status_polling_is_bound_to_operation_id(self):
        status = ast.get_source_segment(self.source, self.methods["_show_capture_status"])
        failed = ast.get_source_segment(self.source, self.methods["_capture_status_failed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_disk_capture"])
        self.assertIn('{"operation_id": operation_id}', self.source[self.source.index('    def _poll_capture_status'):self.source.index('    def _show_capture_status')])
        self.assertIn("lambda: self._poll_capture_status(operation_id, page_generation)", status)
        self.assertIn("lambda: self._poll_capture_status(operation_id, page_generation)", failed)
        self.assertIn('"operation_id": operation_id', cancel)
        self.assertIn("operation_id=operation_id", cancel)


    def test_restore_profiles_use_libadwaita_preference_groups(self):
        start = self.source.index("    def _show_restore_profiles_page")
        end = self.source.index("    def _populate_profile_inventory", start)
        page = self.source[start:end]
        self.assertEqual(page.count("Adw.PreferencesGroup("), 3)
        self.assertIn('title=self.tr("profile_source_target")', page)
        self.assertIn('title=self.tr("profile_definition")', page)
        self.assertIn('title=self.tr("profile_execution")', page)
        self.assertIn("row.add_suffix(widget)", page)
        self.assertIn("row.set_activatable_widget(widget)", page)
        self.assertIn('self.profile_confirmation.set_placeholder_text(self.tr("profile_confirmation_hint"))', page)
        self.assertIn("self.profile_cancel.set_sensitive(False)", page)
        self.assertIn('"inventory"', page)
        self.assertIn('"remote_repositories"', page)


    def test_operation_log_uses_libadwaita_preference_groups(self):
        start = self.source.index("    def _show_operation_log_page")
        end = self.source.index("    def _show_recovery_jobs_page", start)
        page = self.source[start:end]
        self.assertEqual(page.count("Adw.PreferencesGroup("), 4)
        self.assertIn('title=self.tr("oplog_status")', page)
        self.assertIn('title=self.tr("oplog_cancel_group")', page)
        self.assertIn('title=self.tr("oplog_registered")', page)
        self.assertIn("row.set_activatable_widget(self.operation_select)", page)
        self.assertIn("row.set_activatable_widget(cancel)", page)
        self.assertIn('self.operation_confirmation.set_placeholder_text(self.tr("oplog_confirmation_hint"))', page)
        self.assertIn('title=self.tr("oplog_empty")', page)
        self.assertIn("self._refresh_operation_log(None)", page)

    def test_operation_log_catalog_covers_three_locales(self):
        from feclora.ui_catalog import MESSAGES
        required = {"oplog_description", "oplog_status", "oplog_cancel_group",
                    "oplog_cancel_desc", "oplog_confirmation_hint", "oplog_request_cancel",
                    "oplog_registered", "oplog_inspection_errors", "oplog_empty",
                    "oplog_manual_review", "oplog_do_not_repeat", "oplog_not_cancellable",
                    "oplog_select_record", "oplog_cannot_cancel", "oplog_cancel_response_mismatch",
                    "oplog_cancel_requested", "oplog_cancel_failed", "oplog_read_failed"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_restore_profile_callbacks_are_page_and_request_scoped(self):
        page = self.source[self.source.index("    def _show_restore_profiles_page"):self.source.index("    def _populate_profile_inventory")]
        load = ast.get_source_segment(self.source, self.methods["_load_restore_profiles_for_repository"])
        create = ast.get_source_segment(self.source, self.methods["_create_restore_profile"])
        accepted = ast.get_source_segment(self.source, self.methods["_restore_profile_operation_accepted"])
        failed = ast.get_source_segment(self.source, self.methods["_profile_failed"])
        self.assertIn("self._profile_page_generation = self._page_generation", page)
        self.assertIn("page_generation == self._page_generation", page)
        self.assertIn("page_generation == self._page_generation and generation == self._profile_repository_generation", load)
        self.assertIn("request_generation", create)
        self.assertIn('request_kind="create"', create)
        execute = self.source[self.source.index("    def _execute_selected_restore_profile"):self.source.index("    def _restore_profile_operation_accepted")]
        self.assertIn('request_kind="execute"', execute)
        self.assertIn('request_kind == "create"', failed)
        self.assertIn("request_is_current", accepted)
        self.assertIn("self._latest_profile_operation_id = operation_id", accepted)
        self.assertIn("page_generation != self._page_generation", failed)

    def test_restore_profile_cancel_failure_reenables_retry(self):
        failed = ast.get_source_segment(self.source, self.methods["_profile_failed"])
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_restore_profile_operation"])
        self.assertIn("self.profile_cancel.set_sensitive(False)", cancel)
        self.assertIn("operation_id is not None and hasattr(self, \"profile_cancel\")", failed)
        self.assertIn("self.profile_cancel.set_sensitive(True)", failed)
        self.assertIn("operation_id != getattr(self, \"profile_operation_id\", None)", failed)

    def test_restore_profile_status_rejects_mismatched_operation_identity_and_retries(self):
        status = ast.get_source_segment(self.source, self.methods["_show_restore_profile_operation_status"])
        self.assertIn('status.get("operation_id") not in (None, operation_id)', status)
        self.assertIn('self._profile_operation_errors[operation_id] = message', status)
        self.assertIn('lambda: self._poll_restore_profile_operation(operation_id, page_generation)', status)
        self.assertLess(status.index('status.get("operation_id") not in'), status.index('["status"] = status'))
        self.assertIn('operation_id == getattr(self, "profile_operation_id", None)', status)

    def test_restore_profile_status_polling_keeps_operation_identity(self):
        poll = ast.get_source_segment(self.source, self.methods["_poll_restore_profile_operation"])
        status = ast.get_source_segment(self.source, self.methods["_show_restore_profile_operation_status"])
        page = self.source[self.source.index("    def _show_restore_profiles_page"):self.source.index("    def _populate_profile_inventory")]
        self.assertIn('{"operation_id": operation_id}', poll)
        self.assertIn("_show_restore_profile_operation_status(status, operation_id, page_generation)", poll)
        self.assertIn("operation_id != getattr(self, \"profile_operation_id\", None)", status)
        self.assertIn("_poll_restore_profile_operation(pending_operation_id, page_generation)", page)
        self.assertIn('self._profile_operation_results.setdefault(operation_id, {})["status"] = status', status)

    def test_operation_log_cancel_success_checks_response_identity_and_request_state(self):
        callback = ast.get_source_segment(self.source, self.methods["_operation_cancelled"])
        self.assertIn('result.get("operation_id") != operation_id', callback)
        self.assertIn('self._operation_log_failed(', callback)
        self.assertIn('result.get("requested") is True', callback)
        self.assertIn('self.tr("oplog_cancel_worker")', callback)

    def test_operation_log_cancel_feedback_is_scoped_to_selected_operation(self):
        cancel = ast.get_source_segment(self.source, self.methods["_cancel_selected_logged_operation"])
        done = ast.get_source_segment(self.source, self.methods["_operation_cancelled"])
        failed = ast.get_source_segment(self.source, self.methods["_operation_log_failed"])
        self.assertIn("page_generation = self._operation_log_page_generation", cancel)
        self.assertIn("_operation_cancelled(result, operation_id, page_generation)", cancel)
        self.assertIn("selected_id != operation_id", done)
        self.assertIn("page_generation != self._page_generation", done)
        self.assertIn("self._operation_log_errors[operation_id] = str(error)", failed)

    def test_recovery_jobs_use_libadwaita_preference_groups(self):
        start = self.source.index("    def _show_recovery_jobs_page")
        end = self.source.index("    def _refresh_recovery_jobs", start)
        page = self.source[start:end]
        self.assertEqual(page.count("Adw.PreferencesGroup("), 3)
        self.assertIn('title=self.tr("recovery_status")', page)
        self.assertIn('title=self.tr("recovery_jobs")', page)
        self.assertIn('title=self.tr("recovery_inspection_errors")', page)
        self.assertIn('title=self.tr("recovery_empty")', page)
        self.assertIn("row.set_activatable_widget(refresh)", page)
        self.assertIn("self._refresh_recovery_jobs(None)", page)

    def test_history_recovery_and_client_views_surface_inspection_errors(self):
        identifiers = ast.get_source_segment(self.source, self.methods["_inspection_error_identifiers"])
        warning = ast.get_source_segment(self.source, self.methods["_set_inspection_warning"])
        history = ast.get_source_segment(self.source, self.methods["_show_history_rows"])
        recovery = ast.get_source_segment(self.source, self.methods["_show_recovery_jobs"])
        client = ast.get_source_segment(self.source, self.methods["_show_client_job_rows"])
        self.assertIn('response.get("inspection_errors")', identifiers)
        self.assertIn('self.tr("history_inspection_warning")', warning)
        self.assertIn("self.history_inspection_group.set_visible(bool(inspection_errors))", history)
        self.assertIn("self.recovery_jobs_inspection_group.set_visible(bool(inspection_errors))", recovery)
        self.assertIn("self.client_history_inspection_row.set_visible(bool(inspection_errors))", client)

    def test_client_inventory_summary_does_not_overwrite_job_history_status(self):
        page = self.source[
            self.source.index("    def _show_client_jobs_page"):
            self.source.index("    def _refresh_client_job_history")
        ]
        inventory = ast.get_source_segment(self.source, self.methods["_update_client_inventory_summary"])
        history = ast.get_source_segment(self.source, self.methods["_show_client_job_rows"])
        self.assertIn("self.client_inventory_summary", page)
        self.assertIn("self.client_inventory_summary.set_text", inventory)
        self.assertNotIn("self.history_summary.set_text", inventory)
        self.assertIn("self.history_summary.set_text", history)

    def test_raw_disk_capture_preserves_exclusive_age_encryption_modes(self):
        page = self.source[self.source.index('elif page_id == "operations":'):self.source.index('        else:\n            self.page_description.set_text(self.tr("screen_not_migrated"))', self.source.index('elif page_id == "operations":'))]
        start = ast.get_source_segment(self.source, self.methods["_start_disk_capture"])
        mode = ast.get_source_segment(self.source, self.methods["_capture_mode_changed"])
        toggle = ast.get_source_segment(self.source, self.methods["_capture_encryption_changed"])
        self.assertIn('Gtk.CheckButton(label=self.tr("cap_age_encrypt"))', page)
        self.assertIn('Gtk.CheckButton(label=self.tr("cap_passphrase_encrypt"))', page)
        self.assertIn('self.capture_encrypt.connect("toggled", self._capture_encryption_changed)', page)
        self.assertIn('self.capture_passphrase_toggle.connect("toggled", self._capture_encryption_changed)', page)
        self.assertIn("self.capture_passphrase_toggle.set_active(False)", toggle)
        self.assertIn("self.capture_encrypt.set_active(False)", toggle)
        self.assertIn('recipient_encryption_visible = operation_id in {"capture_disk", "capture_partition", "capture_logical_volume", "capture_stratis_filesystem", "capture_btrfs_subvolume"}', mode)
        self.assertIn('passphrase_encryption_visible = operation_id == "capture_disk"', mode)
        self.assertIn('"encrypt": (self.capture_encrypt.get_active() or passphrase_encryption) and not qcow2', start)
        self.assertIn('if operation_id == "capture_disk" and not qcow2 and self.capture_passphrase_toggle.get_active():', start)
        self.assertIn('params["encrypt_passphrase"] = True', start)
        self.assertIn("capture_passphrase = self.capture_passphrase.get_text()", start)

    def test_operation_catalog_covers_english_spanish_and_catalan(self):
        from feclora.ui_catalog import MESSAGES
        required = {"cap_description", "cap_operation", "cap_capture_disk", "cap_restore_disk",
                    "cap_clone_disk", "cap_confirmation_hint", "cap_age_encrypt",
                    "cap_passphrase_encrypt", "cap_ddrescue", "cap_execution_tracking",
                    "cap_start_capture", "cap_cancel_active",
                    "cap_select_image_repository_required", "cap_full_disk_image_required",
                    "cap_repository_writable_required", "cap_absolute_iso_required",
                    "cap_confirmation_prefix", "cap_target_identity_required",
                    "cap_deployment_job_json_invalid_prefix", "cap_deployment_job_json_object",
                    "cap_bundle_name_required", "cap_requesting_generation",
                    "cap_compatible_target_required", "cap_distinct_devices_required",
                    "cap_compatible_image_required", "cap_image_type_mismatch",
                    "cap_reference_source_required", "cap_refresh_inventory_identity",
                    "cap_target_smaller_than_source", "cap_requesting_destructive",
                    "cap_recovery_job_id_required", "cap_requesting_recovery_finalization",
                    "cap_disk_recovery_id_required", "cap_requesting_ddrescue",
                    "cap_stream_destination_required", "cap_requesting_btrfs_receive",
                    "cap_btrfs_receive_required", "cap_incremental_parent_absolute",
                    "cap_requesting_btrfs_capture", "cap_source_image_id_required",
                    "cap_requesting_p2v", "cap_source_disk_required", "cap_invalid_identifier",
                    "cap_encryption_phrase_required", "cap_requesting_capture",
                    "cap_operation_accepted_prefix", "cap_operation_failed_prefix",
                    "cap_age_phrase_delivered", "cap_age_delivery_failed_prefix",
                    "cap_no_compression", "credential_source_path_hint",
                    "cap_disks", "cap_disks_for_ddrescue", "cap_proportional_source_disks",
                    "cap_p2v_source_disks", "cap_clone_source_disks", "cap_partitions",
                    "cap_healthy_lvm_volumes", "cap_stratis_xfs", "cap_btrfs_subvolumes_manual",
                    "cap_restore_target_disks", "cap_restore_target_partitions",
                    "cap_recovery_deployment_artifacts", "cap_recovery_finalization",
                    "cap_no_compatible_devices", "cap_no_compatible_targets", "cap_detected_count",
                    "cap_stream_id_title", "cap_recovery_job_id_title", "cap_recovery_id_title",
                    "cap_image_id_title", "cap_start_ddrescue_recovery", "cap_finalize_ddrescue_recovery",
                    "cap_start_restore", "cap_start_clone", "cap_build_recovery_iso",
                    "cap_build_deployment_bundle", "cap_start_capture_label",
                    "cap_operation_status_prefix", "cap_operation_terminal_prefix",
                    "cap_progress_query_failed_prefix", "cap_cancel_requested_warning"}
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))



    def test_server_and_pxe_action_callbacks_use_captured_window_generation(self):
        server_done = ast.get_source_segment(self.source, self.methods["_server_action_done"])
        server_failed = ast.get_source_segment(self.source, self.methods["_server_action_failed"])
        pxe_done = ast.get_source_segment(self.source, self.methods["_pxe_action_done"])
        pxe_failed = ast.get_source_segment(self.source, self.methods["_pxe_action_failed"])
        self.assertIn("window_generation != self._page_generation", server_done)
        self.assertIn("window_generation != self._page_generation", server_failed)
        self.assertIn("window_generation != self._page_generation", pxe_done)
        self.assertIn("window_generation != self._page_generation", pxe_failed)
        for action in ("_bootstrap_server", "_renew_server_certificate", "_rotate_server_keypair",
                       "_export_server_age_recipients", "_refresh_client_age_recipients"):
            method = ast.get_source_segment(self.source, self.methods[action])
            self.assertIn("window_generation = self._server_window_page_generation", method)
            self.assertIn("window=window_generation", method)
            self.assertIn("_server_action_done(result, page, window)", method)
            self.assertIn("_server_action_failed(error, page, window)", method)
        start = ast.get_source_segment(self.source, self.methods["_start_pxe_services"])
        stop = ast.get_source_segment(self.source, self.methods["_stop_pxe_services"])
        self.assertIn("window=window_generation", start)
        self.assertIn("window=window_generation", stop)


    def test_system_and_inventory_catalog_cover_three_locales(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "sys_querying", "sys_querying_configuration", "sys_querying_services",
            "sys_server_configured", "sys_server_not_configured", "sys_client_configured",
            "sys_client_not_configured", "sys_no_services", "sys_server_detail",
            "sys_client_detail", "sys_yes", "sys_no", "sys_service_prefix",
            "sys_certificate_prefix", "sys_no_details", "sys_no_services_or_certs",
            "inv_reading", "inv_no_devices", "inv_api_no_devices", "inv_count",
            "inv_no_path", "inv_device_desc", "inv_type", "inv_size", "inv_model",
            "inv_filesystem", "inv_mounts",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_system_and_inventory_dynamic_labels_use_translation_catalog(self):
        status = self.source[self.source.index("    def _show_status"):self.source.index("    @staticmethod", self.source.index("    def _show_status"))]
        inventory = self.source[self.source.index("    def _inventory_device_subtitle"):self.source.index("    def _select_placeholder")]
        for key in ("sys_no_services", "sys_server_detail", "sys_client_detail",
                    "sys_no_details", "sys_no_services_or_certs"):
            self.assertIn(key, status)
        for key in ("inv_type", "inv_size", "inv_model", "inv_filesystem", "inv_mounts"):
            self.assertIn(key, inventory)

    def test_credential_removal_checks_repository_references_and_clears_confirmation(self):
        remove = ast.get_source_segment(self.source, self.methods["_remove_repository_credential"])
        self.assertIn("credentials_by_identity", remove)
        self.assertIn("credential_refs", remove)
        self.assertIn('credentials_by_identity[0].get("path") in refs', remove)
        self.assertIn("self.tr('repo_credential_in_use')", remove)
        self.assertIn('self.tr("repo_s3_required_fields")', self.source)
        self.assertIn('self.tr("remote_job_scp_sshfs_required")', self.source)
        self.assertIn('self.tr("remote_job_select_valid_source")', self.source)
        completed = ast.get_source_segment(self.source, self.methods["_repository_action_done"])
        self.assertIn("self.credential_confirmation.set_text", completed)


    def test_visual_remote_job_form_labels_exist_in_supported_ui_dictionaries(self):
        from feclora.ui_catalog import MESSAGES
        required = {
            "remote_job_form_clone_source", "remote_job_form_authorized_clients",
            "remote_job_form_network_interface", "remote_job_form_start_policy",
            "remote_job_form_expected_clients", "remote_job_form_multicast_group",
            "remote_job_form_multicast_port", "remote_job_form_post_action",
            "remote_job_form_confirm_destructive", "remote_job_form_advanced_json",
            "remote_job_form_save_subtitle", "remote_job_form_image_placeholder",
            "remote_job_form_clone_placeholder", "remote_job_form_repository_placeholder",
            "remote_job_form_clients_placeholder", "remote_job_form_interface_placeholder",
            "remote_job_form_expected_placeholder", "remote_job_form_multicast_group_placeholder",
            "remote_job_form_multicast_port_placeholder",
            "remote_job_form_restore", "remote_job_form_save", "remote_job_form_clone",
            "remote_job_form_disk", "remote_job_form_partition", "remote_job_form_logical_volume",
            "remote_job_form_unicast", "remote_job_form_multicast",
            "remote_job_form_manual", "remote_job_form_expected_policy",
            "remote_job_form_none", "remote_job_form_reboot", "remote_job_form_poweroff",
            "remote_job_form_valid", "remote_job_form_required", "remote_job_form_invalid",
        }
        for language in ("en", "es", "ca"):
            with self.subTest(language=language):
                self.assertTrue(required.issubset(MESSAGES[language]))

    def test_remote_job_visual_builder_writes_parseable_json_with_real_newline(self):
        changed = ast.get_source_segment(self.source, self.methods["_remote_job_form_changed"])
        create = ast.get_source_segment(self.source, self.methods["_create_remote_job_from_form"])
        self.assertIn('json.dumps(payload, ensure_ascii=False, indent=2) + "\\n"', changed)
        self.assertIn('json.dumps(job, ensure_ascii=False, indent=2) + "\\n"', create)
        self.assertNotIn('indent=2) + "\\\\n"', changed)
        self.assertNotIn('indent=2) + "\\\\n"', create)

    def test_remote_jobs_page_uses_visual_builder_with_advanced_json_fallback(self):
        page = ast.get_source_segment(self.source, self.methods["_show_remote_jobs_page"])
        self.assertIn("self.remote_job_form = {}", page)
        self.assertIn("self._create_remote_job_from_form", page)
        self.assertIn('Gtk.Expander(label=self.tr("remote_job_form_advanced_json"))', page)
        self.assertIn('self._remote_job_form_changed()', page)
        self.assertIn('self.remote_job_form_rows["source_device"].set_visible(operation == "clone")', self.source)
        self.assertIn('self.api.submit(\n            "create_deployment_job", {"job": job}', self.source)
        form_payload = ast.get_source_segment(self.source, self.methods["_remote_job_form_payload"])
        self.assertIn("build_job_definition", form_payload)
        self.assertIn("confirm_destructive=", form_payload)
        self.assertIn('action == "create_deployment_job_visual"', self.source)
        action_done = ast.get_source_segment(self.source, self.methods["_remote_job_action_done"])
        self.assertIn('if action == "create_deployment_job_visual":', action_done)
        self.assertIn("self._remote_job_form_id = None", action_done)

if __name__ == "__main__":
    unittest.main()
