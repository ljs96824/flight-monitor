import hashlib
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import analyzer
import config_loader
from constraint_fingerprint import constraint_fingerprint
import form_pages
import main
import storage
import web_form as web
from tests import test_r39_custom_time_window_contracts as r39
from tests import test_r63_form_validation_and_quick_update_contracts as r63
from tests import test_r64_internal_source_cache_ledger_migration_contracts as r64
from tests import test_r65_backup_sidecar_restore_forensic_contracts as r65
from tests.form_fixture_contract import without_storage_identity


ROOT = Path(__file__).resolve().parents[1]
MISSING_RETURN = "往返监控需填写返程日期；若只需监控单程，请将行程类型切换为「单程」"
PRIORITY = "生效优先级：分方向完整时间窗 > 通用完整时间窗 > 时段偏好。起止只填一项视为未完成，不覆盖下一层。"
PROTECTED = {
    "analyzer.py": "8aadef328e2241eadf843392c0a2db04c006cfeebf18a3c98ad17f75e12e34f0",
    "main.py": "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3",
    "form_concepts.py": "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6",
    "form_structure.py": "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe",
    "tests/fixtures/form_normalization_baseline_v1.json": "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9",
}


def form(**overrides):
    return r63.form(**{"origin_select": "上海", "destination": "大阪", **overrides})


def window(axis, start, end):
    return {axis + "_start": start, axis + "_end": end}


class FormContract(r63.FormContract):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(main, "SUBSCRIPTIONS_PATH", self.path))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", self.path.with_suffix(".yaml")))
        self.enterContext(patch.object(storage, "DB_PATH", self.path.with_suffix(".db")))
        for target in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError("R66 must remain offline")))
        self.enterContext(patch.object(analyzer, "get_target_history", return_value=[]))
        self.enterContext(patch.object(analyzer, "get_latest_alternatives", return_value=[]))

    def preview(self, values):
        return self.client.post("/defaults_preview", data=values).get_json()

    def submit(self, values):
        response = self.client.post("/subscribe", data=values)
        self.assertEqual(response.status_code, 302)
        subscription_id = response.location.partition("subscription_id=")[2]
        self.assertTrue(subscription_id)
        saved = next(row for row in self.saved() if row["subscription_id"] == subscription_id)
        return response.location, saved

    def load(self, saved):
        return next(row for row in main.load_file_subscriptions()
                    if row["subscription_id"] == saved["subscription_id"])

    def assert_pool(self, prefs, timings, accepted, reject_code="time_preference", constraints=None):
        flights = [r39.flight(dep, arr, f"NH{100 + i}") for i, (dep, arr) in enumerate(timings)]
        result = analyzer.analyze_all_flights(flights, user_preferences=prefs, hard_constraints=constraints)
        ids = {f["flight_combo"] for f in result["roundtrip_candidate_flights"]}
        expected = {f"NH{100 + i}" for i in accepted}
        self.assertEqual(ids, expected)
        excluded = {f["flight_combo"]: f for f in result["excluded_flights"]}
        self.assertEqual(excluded.keys(), {f"NH{100 + i}" for i in range(len(flights))} - expected)
        if reject_code:
            self.assertTrue(all(f["filter_reason_code"] == reject_code for f in excluded.values()), excluded)
        return excluded

    def return_field(self, page, label, *, required, status):
        self.assertRegex(page, r'<label[^>]*data-return-date-label="true"[^>]*>' + re.escape(label) + r"</label>")
        field = re.search(r'<input[^>]*name="return_date"[^>]*>', page)
        self.assertIsNotNone(field)
        self.assertEqual(" required" in field.group(), required)
        self.assertRegex(page, r'id="return-date-status"[^>]*aria-live="polite"[^>]*>' + re.escape(status))


class TestTrack1CrossMidnight(FormContract):
    def test_g01_cross_midnight_and_same_day_bounds_normalize_while_malformed_clocks_and_bad_dates_fail_closed(self):
        for start, end, expected_end, early in (
            ("22:30", "01:30", "01:30", False), ("22:30", "1:30", "01:30", False),
            ("18:00", "09:00", "09:00", True), ("23:00", "06:00", "06:00", False),
            ("22:30", "00:00", "00:00", False), ("16:00", "24:00", "24:00", False),
            ("09:00", "09:00", "09:00", False),
        ):
            expected = [[start, expected_end]]
            legacy = form(time_preference="custom", **window("departure_time", start, end))
            self.assertEqual(web.precise_window(legacy, "departure_time_start", "departure_time_end"), expected)
            self.assertEqual(web.build_subscription(legacy)["advanced_rules"]["time_windows"]["departure"], expected)
            for axis in ("shared_departure", "outbound_departure", "return_departure"):
                values = form(ux2_concept_form="true", round_trip="true", return_date="2026-12-12",
                              **window(axis + "_window", start, end))
                label = "departure" if axis == "shared_departure" else axis
                self.assertEqual(web.build_subscription(values)["advanced_rules"]["time_windows"][label], expected)
                self.assertTrue(self.preview(values)["ok"])
            self.assertIs(web.early_morning_allowed_from_windows("custom", expected), early)
        red_eye = web.build_subscription(form(ux2_concept_form="true", round_trip="true",
                                              return_date="2026-12-12", separate_direction_times="true",
                                              return_allow_redeye="true"))
        self.assertIn("redeye", red_eye["hard_constraints"]["return_departure_slots"])
        for start, end in (("24:00", "01:30"), ("22:30", "24:01"), ("25:00", "01:30"),
                           ("08:99", "09:30"), ("noon", "01:30"), ("08:30:00", "01:30")):
            self.rejected(form(time_preference="custom", **window("departure_time", start, end)))
            self.rejected(form(ux2_concept_form="true", **window("shared_departure_window", start, end)))
        self.rejected(form(depart_date="2026-02-30"))
        self.rejected(form(round_trip="true", return_date="2026-12-09"))
        self.assertFalse(self.path.exists())

    def test_g02_cross_midnight_five_stage_pipeline_submit_persist_load_edit_and_analyze(self):
        timings = [(t, "08:30") for t in ("22:30", "23:59", "00:00", "01:30", "22:29", "01:31", "12:00")]
        for round_trip, windows in (
            (False, {"shared_departure_window": ("22:30", "01:30")}),
            (True, {"outbound_departure_window": ("22:30", "01:30"),
                    "return_departure_window": ("23:15", "02:00"), "return_arrival_window": ("22:30", "00:30")}),
        ):
            bounds = {k: v for axis, pair in windows.items() for k, v in window(axis, *pair).items()}
            values = form(ux2_concept_form="true", round_trip=str(round_trip).lower(),
                          return_date="2026-12-12" if round_trip else "", baggage="not_needed", **bounds)
            preview = self.preview(values)
            self.assertTrue(preview["ok"], preview)
            self.assertIn("22:30-01:30", preview["station_summaries"]["flight_preferences"])
            url, saved = self.submit(values)
            self.assertEqual(url, "/success?subscription_id=" + saved["subscription_id"])
            self.assertIn("22:30-01:30", self.client.get(url).get_data(as_text=True))
            edit = self.client.get("/settings?edit=" + saved["subscription_id"])
            self.assertEqual(edit.status_code, 200)
            edit_html = edit.get_data(as_text=True)
            self.assertRegex(edit_html, r'<details[^>]*data-time-window-group="custom"\s+open')
            if round_trip:
                self.assertRegex(edit_html, r'<details[^>]*data-time-window-group="directional"\s+open')
            for key, value in bounds.items():
                self.assertRegex(edit_html, rf'<input[^>]*name="{key}"[^>]*value="{value}"')
            _, rebuilt = self.submit(r63.projected(dict(saved, _index=saved["subscription_id"])))
            self.assertEqual(rebuilt["subscription_id"], saved["subscription_id"])
            self.assertEqual(
                without_storage_identity(main.normalize_subscription(rebuilt)),
                without_storage_identity(main.normalize_subscription(saved)),
            )
            self.assertEqual(constraint_fingerprint(rebuilt), constraint_fingerprint(saved))
            loaded = self.load(rebuilt)
            prefs = main.subscription_preferences(loaded)
            self.assertEqual(prefs["red_eye_policy_source"], "default_from_form")
            self.assert_pool(prefs, timings, {0, 1, 2, 3})
            if round_trip:
                returned = main._return_phase_preferences(loaded, {})
                self.assert_pool(
                    returned["preferences"], [("23:30", "00:30"), ("23:30", "00:31"), ("23:14", "00:20")], {0},
                    constraints=returned["constraints"],
                )

    def test_g03_independent_no_redeye_and_family_safety_still_override_cross_midnight_custom_window(self):
        probe_timings = [("23:30", "08:30"), ("00:45", "09:15")]
        fields = dict(ux2_concept_form="true", baggage="not_needed",
                      **window("shared_departure_window", "22:30", "01:30"))
        _, control = self.submit(form(**fields))
        control_prefs = main.subscription_preferences(self.load(control))
        self.assert_pool(control_prefs, probe_timings, {0, 1})
        for overrides in ({"companion_constraints": ["no_redeye"]}, {"no_redeye_strict": "true"},
                          {"child_count": "1"}, {"elderly_count": "1"}):
            values = form(**fields, **overrides)
            self.assertEqual(web.build_subscription(values)["hard_constraints"]["departure_time_windows"],
                             [["22:30", "01:30"]])
            _, saved = self.submit(values)
            prefs = main.subscription_preferences(self.load(saved))
            self.assert_pool(prefs, probe_timings, set(), reject_code="red_eye")
            flights = [r39.flight(dep, arr, f"NH{100 + i}") for i, (dep, arr) in enumerate(probe_timings)]
            kept, raw_excluded, _ = analyzer._apply_user_preferences(flights, prefs)
            self.assertEqual(kept, [])
            self.assertEqual(len(raw_excluded), 2)
            cue = "老人/儿童" if "child_count" in overrides or "elderly_count" in overrides else "独立禁红眼"
            for row in raw_excluded:
                self.assertIn(cue, row["exclude_reason"])


class TestTrack2ReturnDates(FormContract):
    def test_g04_round_trip_empty_return_date_stays_fail_closed_with_actionable_error_and_preserves_inputs(self):
        for page, mode in (("quick", "quick"), ("full", "precise")):
            values = r63.form(form_page=page, monitor_mode=mode, origin_select="上海", destination="北京",
                              round_trip="true", same_day_round_trip="false", return_date="", travel_scenario="tourism")
            response = self.client.post("/subscribe", data=values)
            self.assertEqual(response.status_code, 400)
            body = response.get_data(as_text=True)
            self.assertRegex(body, r'class="server-error"[^>]*>' + re.escape(MISSING_RETURN))
            self.assertIn('id="return-date-status" class="location-status field-status-error"', body)
            self.return_field(body, "返程日期（往返必填）", required=True, status=MISSING_RETURN)
            for name in ("destination", "depart_date"):
                self.assertRegex(body, rf'<input[^>]*name="{name}"[^>]*value="{values[name]}"')
            self.assertIn('value="上海"', body)
            self.assertRegex(body, r'name="travel_scenario"[^>]*value="tourism" checked')
            preview = self.preview(values)
            self.assertIs(preview["ok"], False)
            self.assertEqual(preview["error"], MISSING_RETURN)
            self.assertFalse(self.path.exists())
            self.start.assert_not_called()
        _, single = self.submit(form(round_trip="false", return_date=""))
        self.assertIs(single["round_trip"], False)
        self.assertIsNone(single["return_date"])
        _, same_day = self.submit(form(round_trip="true", same_day_round_trip="true", return_date=""))
        self.assertEqual(same_day["return_date"], same_day["depart_date"])

    def test_g05_server_rendered_return_date_required_labels_and_status_across_quick_full_and_edit_modes(self):
        for route in ("/", "/settings"):
            self.return_field(
                self.client.get(route).get_data(as_text=True), "返程日期（往返必填）", required=True,
                status="当前为往返监控，请填写返程日期；若只需监控单程，请将行程类型切换为「单程」。",
            )
        for same_day, label, status in (
            (False, "返程日期（单程无需填写）", "已切换为单程监控，无需填写返程日期。"),
            (True, "返程日期（当天往返自动同出发日）", "当天往返将自动使用出发日期作为返程日期。"),
        ):
            _, saved = self.submit(form(round_trip="false", same_day_round_trip=str(same_day).lower()))
            body = self.client.get("/settings?edit=" + saved["subscription_id"]).get_data(as_text=True)
            self.return_field(body, label, required=False, status=status)
            self.assertIn(PRIORITY + "支持跨午夜时段（如 22:30 至 01:30）。", body)

    def test_g06_ux3_visibility_locks_inline_trip_direction_linkage_and_smoke_markers_remain_exact(self):
        self.assertEqual(form_pages.VISIBILITY_CONTRACTS, {
            "passenger-profile", "notification-email", "business-scenario", "transfer-details", "mixed-cabin",
        })
        source = form_pages.FORM_PAGE_TEMPLATE
        self.assertEqual(source.count("element.hidden ="), 6)
        for banned in ("data-show-if", "data-advanced-depth", "details.open =", "setAttribute('open'", "classList.toggle('open'"):
            self.assertNotIn(banned, source)
        for cue in ("updateTripDirectionState", "returnInput.disabled = true", "returnInput.required = true",
                    MISSING_RETURN, "返程日期不能早于出发日期"):
            self.assertIn(cue, source)
        self.assertEqual(source.count("returnInput?.focus()"), 2)
        self.assertRegex(source, r"if \(!returned\) \{\s*event\.preventDefault\(\);")
        self.assertRegex(source, r"returned < depart\) \{\s*event\.preventDefault\(\);")
        rendered = self.client.get("/settings").get_data(as_text=True)
        self.assertEqual(rendered.count("data-form-section="), 6)
        self.assertEqual(rendered.count("<details "), 4)
        raw = (ROOT / "scripts/ui_smoke_driver.mjs").read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha256(b"".join(raw.splitlines(keepends=True)[:50])).hexdigest(),
                         "0db6dc5662fa1031d663a127328c71ceba4e705df9454a5ca9c5800b70841cb0")
        self.assertIn("页1往返必填与单往返联动=PASS", raw.decode("utf-8"))


class TestTrack4Guards(unittest.TestCase):
    def test_g07_r63_r64_r65_and_ux_guard_suites_remain_green_and_unmodified_ast_locks_hold(self):
        for path, digest in PROTECTED.items():
            raw = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest, path)
        r39.TestTrack1MinutePrecisionAndProvenance("test_g04_cross_midnight_and_union").debug()
        r63.TestTrack4Guards("test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact").debug()
        r64.TestTrack4Guards("test_g07_protected_files_r63_guard_chain_and_sqlite_connect_registry_remain_exact").debug()
        for name in (
            "test_form_ux3_two_pages.FormUx3TwoPagesTest.test_interaction_script_only_toggles_the_five_whitelisted_contracts",
            "test_form_ux31_render_completeness.FormUx31RenderCompletenessTest.test_full_page_renders_every_canonical_input_exactly_once",
            "test_form_ux32_native_details.FormUx32NativeDetailsTest.test_full_page_uses_exactly_two_closed_native_details_groups",
            "test_form_ux33_scenario_time_windows.FormUx33RenderingTest.test_no_new_custom_javascript_controls_native_details",
            "test_form_ux34_parallel_dimensions.FormUx34ParallelDimensionsTest.test_business_group_and_transfer_details_are_whitelisted_visibility_contracts",
            "test_form_ux36_transfer_visibility.FormUx36TransferVisibilityTest.test_transfer_and_mixed_cabin_are_whitelisted_visibility_contracts",
            "test_form_ux_quick_finish.FormUxQuickFinishTest.test_quick_page_is_the_static_short_path_and_links_to_full_settings",
        ):
            unittest.TestLoader().loadTestsFromName(name).debug()
        self.assertEqual(r65.backup.RUNTIME_BACKUP_SPEC["version"], "runtime_backup_v2")

    def test_g08_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact(self):
        r64.TestTrack4Guards("test_g08_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()
