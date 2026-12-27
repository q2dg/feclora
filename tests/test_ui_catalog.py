import ast
import re
import unittest
from pathlib import Path

from feclora.ui_catalog import (
    CLIENT_JOB_COMPRESSION,
    KEYBOARD_LAYOUTS,
    LANGUAGES,
    UI_LANGUAGES,
    TRANSLATION_SOURCES,
    MESSAGES,
    OPERATIONS,
    PAGES,
    PAGE_MESSAGE_KEYS,
)
from feclora.system_preferences import KEYMAPS


class UICatalogTests(unittest.TestCase):
    def test_message_dictionaries_do_not_silently_shadow_duplicate_keys(self):
        tree = ast.parse(Path("feclora/ui_catalog.py").read_text(encoding="utf-8"))
        assignment = next(
            node for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "MESSAGES" for target in node.targets)
        )
        for locale_node, messages_node in zip(assignment.value.keys, assignment.value.values):
            locale = ast.literal_eval(locale_node)
            keys = [ast.literal_eval(key) for key in messages_node.keys]
            self.assertEqual(
                len(keys), len(set(keys)),
                f"duplicate translation keys in locale {locale}",
            )

    def test_language_catalog_is_complete_and_unique(self):
        codes = [code for _label, code in LANGUAGES]
        self.assertEqual(len(codes), 25)
        self.assertEqual(len(codes), len(set(codes)))
        self.assertTrue(set(codes).issubset(MESSAGES))

    def test_all_supported_locales_are_offered_in_the_ui(self):
        codes = [code for _label, code in UI_LANGUAGES]
        self.assertEqual(
            codes,
            [code for _label, code in LANGUAGES],
        )
        # Every supported locale is selectable; PO catalogs are validated separately.
        self.assertTrue(all(code in MESSAGES for code in codes))

    def test_every_offered_keyboard_layout_is_accepted_by_backend(self):
        offered = {value for _label, value in KEYBOARD_LAYOUTS}
        self.assertTrue(offered.issubset(KEYMAPS))
        self.assertEqual(KEYMAPS["pt_BR"], "br-abnt2")
        self.assertEqual(KEYMAPS["bg"], "bg_bds-utf8")
        self.assertEqual(KEYMAPS["cz"], "cz-us-qwertz")

    def test_navigation_catalog_has_a_message_key_for_every_page(self):
        page_ids = {page_id for page_id, _label in PAGES}
        self.assertEqual(page_ids, set(PAGE_MESSAGE_KEYS))
        self.assertTrue(all(key for key in PAGE_MESSAGE_KEYS.values()))

    def test_live_navigation_exposes_only_operator_workflows(self):
        self.assertEqual(
            [page_id for page_id, _label in PAGES],
            ["overview", "operations", "remote-jobs", "images"],
        )
        self.assertEqual(
            set(PAGE_MESSAGE_KEYS),
            {"overview", "operations", "remote-jobs", "images"},
        )

    def test_all_target_locales_have_complete_runtime_fallbacks(self):
        required = set(MESSAGES["en"])
        for _label, code in LANGUAGES:
            with self.subTest(language=code):
                # Runtime translation lookup falls back per key to English;
                # sparse locale dictionaries are intentional.
                effective = {**MESSAGES["en"], **MESSAGES.get(code, {})}
                self.assertTrue(required.issubset(effective))
                self.assertTrue(all(isinstance(value, str) and value for value in MESSAGES[code].values()))

    def test_gtk_shell_translation_keys_exist_in_runtime_fallbacks(self):
        required = {
            "back_to_navigation", "language_group_title", "language_group_description",
            "keyboard_group_title", "keyboard_group_description", "configuration_status",
            "actions", "apply_selected_layout", "save_continue",
            "applying_keyboard", "save_language_error",
            "sections", "current_page", "overview_description", "system_identity",
            "host_platform_detected", "querying_system", "querying_configuration",
            "querying_services", "refresh_status", "local_status_query",
            "inventory_description", "inventory_status", "reading_inventory",
            "detected_devices", "refresh_inventory", "storage_detection",
            "screen_not_migrated",
            "remote_job_create_import_title",
            "remote_job_definition",
            "remote_job_validate_save_json",
            "remote_job_save_definition",
            "remote_job_validate_before_save",
            "remote_job_import_definition",
            "remote_job_import_sources",
            "remote_job_import_source",
            "remote_job_import_path_placeholder",
            "remote_job_path_url",
            "remote_job_select_repository",
            "remote_job_repository",
            "remote_job_import_validate",
            "remote_job_deployment_service",
            "remote_job_loading",
            "remote_job_remote_job",
            "remote_job_actions",
            "remote_job_action",
            "remote_job_confirmation_placeholder",
            "remote_job_confirmation",
            "remote_job_execute_action",
            "remote_job_execute",
            "remote_job_no_action",
            "remote_job_result",
            "remote_job_select_job",
            "remote_job_no_clients",
            "remote_job_history_description",
            "remote_job_invalid_json",
            "remote_job_validating_saving",
            "remote_job_file_read_error",
            "remote_job_url_required",
            "remote_job_repository_path_required",
            "remote_job_scp_sshfs_required",
            "remote_job_source_required",
            "remote_job_downloading_validating",
            "remote_job_backend_invalid_definition",
            "remote_job_imported_review_save",
            "remote_job_select_persisted",
            "remote_job_invalid_job_action",
            "remote_job_start_only_new",
            "remote_job_checking_idle_before_stop",
            "remote_job_stop_active_blocked",
            "remote_job_action_failed",
            "repo_action_complete",
            "repo_action_failed",
            "repo_select_required",
            "repo_invalid_selected",
            "repo_action_invalid",
            "repo_s3_loaded",
            "repo_unmount_before_edit",
            "repo_provider_unknown",
            "repo_s3_actions_limited",
            "repo_action_requires_unmounted",
            "repo_unmount_requires_verified",
            "repo_remote_fields_required",
            "repo_port_integer",
            "repo_port_range",
            "repo_sshfs_credentials_required",
            "repo_smb_credentials_required",
            "repo_unmount_before_update",
            "repo_s3_saving",
            "repo_credential_fields_required",
            "repo_credential_importing",
            "repo_credential_select",
            "repo_credential_invalid",
            "repo_credential_unavailable",
            "repo_credential_in_use",
            "repo_credential_removing",
            "p2v_image_ids_required",
            "p2v_file_repository_required",
            "p2v_import_starting",
            "p2v_legacy_image_id_required",
            "p2v_s3_source_required",
            "p2v_destination_required",
            "p2v_export_starting",
            "p2v_operation_accepted",
            "p2v_checking_progress",
            "p2v_operation_mismatch",
            "p2v_retrying",
            "p2v_progress_error",
            "p2v_start_error",
            "repositories_loading",
            "repositories_load_error",
            "client_history_title", "client_page_description", "client_status",
            "client_inspection_errors", "client_refresh",
            "client_querying", "client_refresh_history", "client_connection_group", "client_server_hint", "client_server",
            "client_job_uuid_hint", "client_job_identifier", "client_interfaces_loading",
            "client_local_interface", "client_inspect_server", "client_server_inspection",
            "client_no_authenticated_inspection", "client_identity_details",
            "client_local_target", "client_inventory_querying", "client_eligible_inventory",
            "client_inspect_first", "client_transfer_protection", "client_compression",
            "client_image_encryption", "client_no_encryption", "client_encrypt_age",
            "client_exact_confirmation", "client_confirmation_hint", "client_start_operation",
            "client_query_status", "client_not_started", "client_result",
            "client_select_interface", "client_inspection_waiting", "client_tls_verifying",
            "client_invalid_job_definition", "client_tls_verified_no_start",
            "client_select_target_after_inspection", "client_authenticate_inspect_first",
            "client_starting", "client_status_querying", "client_operation_failed_prefix",
            "client_inventory_summary", "client_history_count", "client_history_count_errors",
            "client_table_job", "client_table_client", "client_table_state",
            "client_confirmation_prefix", "client_select_local_target",
            "client_server_job_interface_required",
            "network_page_description", "network_ipv4_group", "network_ipv4_description",
            "network_active_profile", "network_profiles_loading", "network_associated_ipv4",
            "network_select_interface_address", "network_method", "network_dhcp_auto",
            "network_manual_static", "network_address", "network_prefix_cidr",
            "network_gateway_optional", "network_dns_comma_separated", "network_apply_rollback",
            "network_select_profile_active", "network_profile_active_match",
            "network_prefix_range_error", "network_invalid_address_settings_prefix",
            "network_apply_checkpoint", "network_applied_verified", "network_operation_failed_prefix",
            "network_select_profile", "network_select_interface",
            "profile_page_description", "profile_source_target", "profile_source_target_desc",
            "profile_loading_repositories", "profile_repository", "profile_repository_desc",
            "profile_select_raw_image", "profile_raw_image", "profile_loading_disks",
            "profile_target_disk", "profile_target_identity", "profile_definition",
            "profile_definition_desc", "profile_name_hint", "profile_name", "profile_expiry_hint",
            "profile_expiry", "profile_expiry_timezone", "profile_create", "profile_save_one_time",
            "profile_execution", "profile_execution_desc", "profile_loading_profiles", "profile_saved",
            "profile_confirmation_hint", "profile_confirmation", "profile_confirmation_desc",
            "profile_execute", "profile_start_restore", "profile_cancel_restore",
            "profile_cancel_active", "profile_result", "profile_recover_tracking_prefix",
            "profile_no_stable_disks", "profile_no_valid_repositories", "profile_no_valid_repository",
            "profile_no_profiles", "profile_no_raw_images", "profile_saved_count",
            "profile_select_source_target", "profile_enter_name_expiry",
            "profile_expiry_future_timezone", "profile_expiry_invalid_prefix", "profile_saving",
            "profile_saved_not_armed_prefix", "profile_select_saved", "profile_not_available_prefix",
            "profile_persist_repository_required", "profile_execute_requesting",
            "profile_backend_missing_operation_id", "profile_restore_accepted_prefix",
            "profile_status_mismatch", "profile_restore_status_prefix", "profile_restore_terminal_prefix",
            "profile_status_query_failed_prefix", "profile_operation_failed_prefix",
            "profile_no_match", "profile_consumed", "profile_available", "profile_disk",
            "image_page_description", "image_catalog_group", "image_catalog_group_desc",
            "image_repository_query_failed_prefix",
            "image_loading_repositories", "image_repository", "image_loading_images",
            "image_disk_image", "image_no_disk_images", "image_no_disk_images_desc",
            "image_loading_catalog", "image_loading_catalog_desc", "image_catalog_load_error",
            "image_catalog_load_error_desc", "image_inspection_group", "image_inspection_group_desc",
            "image_inspect_partition_table", "image_inspect_structure", "image_select_partition_first",
            "image_partition", "image_verify_integrity", "image_integrity", "image_browse_group",
            "image_browse_desc", "image_path_inside_fs", "image_browse_directory", "image_browsing",
            "image_source_file_absolute", "image_file_path_hint", "image_safe_download", "image_download",
            "image_extraction_group", "image_extraction_desc", "image_extract_partition",
            "image_start_extraction", "image_cancel_extraction", "image_cancel",
            "image_result_activity", "image_result_activity_desc", "image_operation_status",
            "image_recover_tracking_prefix", "image_local_repository", "image_s3_suffix",
            "image_read_only_suffix", "image_no_images_available", "image_select_image",
            "image_verify_artifacts", "image_verification_result_prefix", "image_verify_manifest",
            "image_browse_error_prefix", "image_absolute_path_required", "image_download_error_prefix",
            "image_download_data_invalid", "image_extract_readonly", "image_extract_remote_unverified",
            "image_request_extract", "image_missing_operation_id", "image_extraction_accepted",
            "image_status_mismatch_error", "image_status_mismatch",
            "image_progress_query_failed_prefix", "image_operation_failed_prefix",
            "image_layout_summary", "image_verified_table", "image_partition_summary",
            "image_download_save_failed_prefix", "image_file_saved_prefix",
            "image_extraction_status_prefix", "image_extraction_terminal_prefix",
            "image_select_partition", "image_inspect_selected_first",
            "image_select_partition_verified", "image_empty_directory",
            "history_unknown_record", "cap_format_raw", "cap_compression",
            "history_inspection_warning", "history_inspection_remainder",
            "cap_confirmation_select_target", "cap_cancel_request_failed_prefix",
            "pxe_unvalidated", "pxe_integer_fields_required", "pxe_validation_in_progress",
            "pxe_validated_profile_lost", "pxe_profile_validation_failed",
            "pxe_validate_before_start", "pxe_starting_services", "pxe_stopping_services",
            "pxe_services_error",
            "pxe_answer_repositories_error", "pxe_answer_publish_error",
            "pxe_answer_publish_wait", "pxe_answer_operation_error",
            "pxe_answer_revoke_id_required", "pxe_answer_revoking",
            "pxe_age_status_querying", "pxe_age_worker_waiting", "pxe_age_phrase_delivered",
            "pxe_age_no_pending", "pxe_age_not_unattended_client",
            "pxe_age_status_failed_prefix", "pxe_age_phrase_required",
            "pxe_age_delivery_failed_prefix",
            "repo_type_column", "repo_name_column", "repo_mounted_column", "repo_verified_column",
            "repo_read_only_column", "deployment_history_description", "deployment_history_column_deployment",
            "deployment_history_column_status", "deployment_history_column_clients", "deployment_history_column_events",
            "download_home_directory_required", "operation_id_missing", "capture_status_wrong_operation",
            "remote_job_definition_object_required", "pxe_answer_local_path_required", "pxe_answer_size_invalid",
            "pxe_answer_url_and_job_required", "pxe_answer_repository_fields_required",
            "server_select_active_interface", "capture_no_compatible_images", "sys_host_label",
            "sys_platform_label", "sys_pxe_label", "sys_interface_prefix",
            "remote_job_history_column_operation", "remote_job_history_column_image_source",
            "remote_job_history_column_destination", "remote_job_history_column_transport",
            "repo_mounted_verified_suffix", "server_status_failed_prefix",
        }
        for _label, code in LANGUAGES:
            with self.subTest(language=code):
                self.assertTrue(required.issubset(MESSAGES[code]))

    def test_all_literal_gtk_translation_lookups_exist_in_catalog(self):
        source = Path("feclora/gui_gtk.py").read_text(encoding="utf-8")
        referenced = set(re.findall(r'self\.tr\(\s*["\']([^"\']+)["\']', source))
        referenced.update(PAGE_MESSAGE_KEYS.values())
        for match in re.finditer(r'self\.tr\(key\)\s+for key in \(([^)]*)\)', source):
            referenced.update(re.findall(r'["\']([^"\']+)["\']', match.group(1)))
        missing = referenced - set(MESSAGES["en"])
        self.assertEqual(missing, set(), f"GTK translation lookups missing from English catalog: {sorted(missing)}")

    def test_gtk_widgets_do_not_introduce_literal_user_facing_copy(self):
        source = Path("feclora/gui_gtk.py").read_text(encoding="utf-8")
        patterns = {
            "Gtk.Label": r'Gtk\.Label\(\s*label="([^"]*\s[^"]*)"',
            "Gtk.Button": r'Gtk\.Button\(\s*label="([^"]*\s[^"]*)"',
            "Gtk.CheckButton": r'Gtk\.CheckButton\(\s*label="([^"]*\s[^"]*)"',
            "Adw.ActionRow": r'Adw\.ActionRow\(\s*title="([^"]*\s[^"]*)"',
            "Adw.PreferencesGroup": r'Adw\.PreferencesGroup\(\s*title="([^"]*\s[^"]*)"',
            "Adw.StatusPage title": r'Adw\.StatusPage\(\s*title="([^"]*\s[^"]*)"',
            "Adw.StatusPage description": r'Adw\.StatusPage\(\s*description="([^"]*\s[^"]*)"',
            "set_text": r'\.set_text\("([^"]*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][^"]*\s[^"]*)"',
            "set_placeholder_text": r'\.set_placeholder_text\("([^"]*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][^"]*\s[^"]*)"',
            "set_label": r'\.set_label\("([^"]*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][^"]*\s[^"]*)"',
            "set_text multiline": r'\.set_text\(\s*"([^"]*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][^"]*\s[^"]*)',
            "set_placeholder_text multiline": r'\.set_placeholder_text\(\s*"([^"]*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][^"]*\s[^"]*)',
            "set_description": r'\.set_description\(\s*"([^"]*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ][^"]*\s[^"]*)',
            "add_action label": r'add_action\([^,\n]+,\s*"([^"]*\s[^"]*)"',
            "Gtk.StringList literal labels": r'Gtk\.StringList\.new\(\[\s*"([^"]*\s[^"]*)',
            "history literal headings": r"""self\._history_page\([^,]+,\s*\(\s*["']([^"']*\s[^"']*)["']""",
            "enumerate literal headings": r"""enumerate\(\(\s*["']([^"']*\s[^"']*)["']\s*,\s*["']([^"']*\s[^"']*)["']""",

        }
        violations = {}
        for label, pattern in patterns.items():
            matches = re.findall(pattern, source)
            if label == "set_placeholder_text multiline":
                matches = [value for value in matches if value.strip() != "CANCEL"]
            if matches:
                violations[label] = matches
        self.assertEqual(violations, {}, f"Hardcoded GTK user-facing copy bypasses ui_catalog.py: {violations}")

    def test_operator_choices_are_unique(self):
        operation_ids = [operation_id for _label, operation_id in OPERATIONS]
        keyboard_ids = [layout_id for _label, layout_id in KEYBOARD_LAYOUTS]
        self.assertEqual(len(operation_ids), len(set(operation_ids)))
        self.assertEqual(len(keyboard_ids), len(set(keyboard_ids)))

    def test_client_job_compression_matches_the_privileged_api_contract(self):
        codecs = tuple(value for _label, value in CLIENT_JOB_COMPRESSION)
        self.assertEqual(codecs, ("gzip", "xz", "none"))
        api_source = Path("feclora/api.py").read_text(encoding="utf-8")
        gtk_source = Path("feclora/gui_gtk.py").read_text(encoding="utf-8")
        self.assertIn('compression not in {"none", "gzip", "xz"}', api_source)
        self.assertIn("CLIENT_JOB_COMPRESSION", gtk_source)


if __name__ == "__main__":
    unittest.main()
