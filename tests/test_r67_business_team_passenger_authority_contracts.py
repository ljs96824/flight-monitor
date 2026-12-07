from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import analyzer
import collection_plan
import config_loader
from constraint_fingerprint import constraint_fingerprint
import form_pages
import main
import notifier
import pricing
import storage
import web_form as web
from tests import test_r63_form_validation_and_quick_update_contracts as r63
from tests import test_r64_internal_source_cache_ledger_migration_contracts as r64
from tests import test_r66_cross_midnight_window_and_quick_return_ux_contracts as r66
from tests.form_fixture_contract import without_storage_identity


ROOT = Path(__file__).resolve().parents[1]
DEPART = "2099-12-10"
ADULTS = {"adult": 20, "child": 0, "elderly": 0, "infant": 0}
ONE = {**ADULTS, "adult": 1}
COMPOSITION_ERROR = "团队人数与乘客构成不一致"
ADULT_ERROR = "成人人数与团队人数不一致"
SEAT_ERROR = "混舱座位合计必须等于出行总人数"
PROTECTED = {
    "main.py": (178961, "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "cabin_allocation.py": (7001, "4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "form_concepts.py": (37206, "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6"),
    "notifier.py": (666818, "084e07e61ca3e407b84d316137cd30355a8b58bf6af5a51597f83b0a400cb9ed"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
    "test_same_day_business_mode.py": (77107, "066ae51ff5c0c7500d5a8a992558bb037fa03e0b337e9ddbaa81c5349e8a2dcd"),
}


def form(**overrides):
    defaults = {
        "travel_scenario": "business", "team_passenger_count": "20",
        "adult_count": "1", "depart_date": DEPART, "round_trip": "false",
        "origin_select": "PVG", "destination": "PEK", "baggage": "not_needed",
    }
    return r63.form(**{**defaults, **overrides})


def legacy_team(fresh):
    old = deepcopy(fresh)
    old["companions"] = "solo"
    old["preferences"]["travelers"] = "solo"
    old["soft_preferences"]["companions"] = "solo"
    for key in ("preferences", "soft_preferences"):
        old[key]["passengers"] = ONE.copy()
    return old


def quote(number, price):
    return {
        "flight_combo": number, "price": price, "cabin_class": "economy", "stops": 0,
        "total_duration_min": 135, "airlines": ["MU"], "source": "juhe", "data_source": "juhe",
        "route_summary": "PVG-PEK", "departure_time": "10:00", "arrival_time": "12:15",
        "segments": [{"flight_no": number, "airline": "MU", "dep_airport": "PVG", "arr_airport": "PEK",
                      "dep_time": "10:00", "arr_time": "12:15", "duration_min": 135}],
        "layovers": [],
    }


class BusinessTeamContracts(r63.FormContract):
    def setUp(self):
        super().setUp()
        self.root = self.path.parent
        absent = self.root / "absent-runtime.yaml"
        self.enterContext(patch.object(main, "SUBSCRIPTIONS_PATH", self.path))
        self.enterContext(patch.object(main, "RUNTIME_SETTINGS_PATH", absent))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", absent))
        self.enterContext(patch.object(collection_plan, "RUNTIME_CONFIG_PATH", absent))
        self.enterContext(patch.object(storage, "DB_PATH", self.root / "prices.db"))
        for target in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError("R67 must remain offline")))
        self.enterContext(patch.object(analyzer, "get_target_history", return_value=[]))
        self.enterContext(patch.object(analyzer, "get_latest_alternatives", return_value=[]))
        for module in (main, web, analyzer, storage, notifier):
            self.enterContext(patch.object(module, "safe_log"))

    def post_subscription(self, values):
        response = self.client.post("/subscribe", data=values)
        self.assertEqual(response.status_code, 302)
        uid = response.location.partition("subscription_id=")[2]
        self.assertTrue(uid)
        self.assertEqual(response.location, "/success?subscription_id=" + uid)
        return next(item for item in self.saved() if item["subscription_id"] == uid)

    def assert_counts(self, subscription, counts, companions, *, built=False):
        total = sum(counts.values())
        for name in ("basic", "preferences", "soft_preferences"):
            self.assertEqual(subscription[name]["passenger_count"], total, name)
        for name in ("preferences", "soft_preferences"):
            self.assertEqual(subscription[name]["passengers"], counts, name)
        if built:
            self.assertEqual(subscription["passenger_count"], total)
        self.assertEqual(subscription.get("companions"), companions)
        self.assertEqual(subscription["preferences"]["travelers"], companions)
        self.assertEqual(subscription["soft_preferences"]["companions"], companions)

    def assert_rejected(self, values, cue):
        before = self.path.read_bytes() if self.path.exists() else None
        with self.assertRaisesRegex(ValueError, cue):
            web.build_subscription(values)
        response = self.client.post("/subscribe", data=values)
        self.assertEqual(response.status_code, 400)
        self.assertIn(cue, response.get_data(as_text=True))
        preview = self.client.post("/defaults_preview", data=values).get_json()
        self.assertIs(preview["ok"], False)
        self.assertIn(cue, preview["error"])
        self.assertEqual(before, self.path.read_bytes() if self.path.exists() else None)
        self.start.assert_not_called()

    def test_g01_build_resolves_one_team_authority_without_leaking_nonbusiness_counts(self):
        for adult in ("1", "", "20"):
            built = web.build_subscription(form(adult_count=adult))
            self.assert_counts(built, ADULTS, "multiple", built=True)
            self.assertEqual(built["hard_constraints"]["team_passenger_count"], 20)
        family = web.build_subscription(form(adult_count="18", child_count="1", elderly_count="1", infant_count="0"))
        self.assert_counts(family, {"adult": 18, "child": 1, "elderly": 1, "infant": 0}, "with_elderly_child", built=True)
        for values in (form(monitor_mode="quick", form_page="quick"), form(travel_scenario="tourism")):
            normalized = web.build_subscription(values)
            self.assert_counts(normalized, ONE, "solo", built=True)
            for layer in ("constraints", "hard_constraints"):
                self.assertIsNone(normalized[layer]["team_passenger_count"])
                self.assertEqual(normalized[layer]["economy_seats"], 1)
        unset = web.build_subscription(form(team_passenger_count="0", adult_count="", passenger_count="3"))
        self.assert_counts(unset, {**ONE, "adult": 3}, "multiple", built=True)

    def test_g02_all_write_and_preview_boundaries_reject_conflicting_composition(self):
        for fields, cue in (
            ({"adult_count": "1", "child_count": "2"}, COMPOSITION_ERROR),
            ({"adult_count": "2", "elderly_count": "1", "team_passenger_count": "5"}, COMPOSITION_ERROR),
            ({"adult_count": "2", "infant_count": "1", "team_passenger_count": "2"}, COMPOSITION_ERROR),
            ({"adult_count": "3"}, ADULT_ERROR),
            ({"adult_count": "2", "team_passenger_count": "8"}, ADULT_ERROR),
            ({"adult_count": "0", "child_count": "0", "elderly_count": "0", "infant_count": "0"},
             "乘客总人数必须至少为1"),
        ):
            self.assert_rejected(form(**fields), cue)

    def test_g03_load_repairs_legacy_default_adult_and_isolates_corrupt_records(self):
        current = self.post_subscription(form())
        old = dict(legacy_team(current), id="legacy-team")
        for item in (current, old):
            self.assertEqual(analyzer.get_total_passengers(item), (20, ADULTS))
            self.assert_counts(main.normalize_subscription(item), ADULTS, "multiple")
        corrupt = []
        for label, overrides in (
            ("mismatched-family", {"child": 2}),
            ("mismatched-adult", {"adult": 3}),
            ("mismatched-total", {}),
        ):
            item = dict(deepcopy(old), id=label)
            if overrides:
                for layer in ("preferences", "soft_preferences"):
                    item[layer]["passengers"].update(overrides)
            else:
                item["basic"]["passenger_count"] = 5
            with self.assertRaises(ValueError):
                analyzer.get_total_passengers(item)
            with self.assertRaises(ValueError):
                main.normalize_subscription(item)
            corrupt.append(item)
        for bad in ("abc", 1.5, True, -2):
            item = deepcopy(old)
            item["hard_constraints"]["team_passenger_count"] = bad
            with self.assertRaises(ValueError):
                analyzer.get_total_passengers(item)

        self.path.write_text(json.dumps([current, *corrupt, old], ensure_ascii=False), encoding="utf-8")
        failures = []
        result = main.load_file_subscriptions(failures=failures)
        self.assertEqual(len(result), 2)
        self.assertEqual({row["id"] for row in failures}, {row["id"] for row in corrupt})
        self.assertEqual(len(failures), 3)
        for item in result:
            self.assert_counts(item, ADULTS, "multiple")

    def test_g04_all_cabins_share_resolved_seat_total_and_mismatched_legacy_is_rejected(self):
        for fields, seats in (
            ({"cabin_arrangement": "economy_all"}, (0, 20)),
            ({"cabin_arrangement": "business_all"}, (20, 0)),
            ({"cabin_arrangement": "mixed", "cabin_allocation_ui": "types", "cabin_business_types": ["adult"]}, (20, 0)),
            ({"cabin_arrangement": "mixed", "business_seats": "2", "economy_seats": "18"}, (2, 18)),
        ):
            built = web.build_subscription(form(**fields))
            for item in (built, main.normalize_subscription(built)):
                self.assert_counts(item, ADULTS, "multiple", built=item is built)
                for layer in ("constraints", "hard_constraints"):
                    rules = item[layer]
                    self.assertEqual((rules["business_seats"], rules["economy_seats"]), seats)
                    if fields["cabin_arrangement"] == "business_all":
                        self.assertEqual(rules["budget_scope"], "all")
        with self.assertRaisesRegex(ValueError, SEAT_ERROR):
            web.build_subscription(form(cabin_arrangement="mixed", business_seats="2", economy_seats="6"))
        invalid = dict(web.build_subscription(form()), id="mismatched-seats")
        for name in ("constraints", "hard_constraints"):
            invalid[name].update(cabin_arrangement="mixed", business_seats=2, economy_seats=6)
        self.path.write_text(json.dumps([invalid], ensure_ascii=False), encoding="utf-8")
        failures = []
        self.assertEqual(main.load_file_subscriptions(failures=failures), [])
        self.assertEqual(len(failures), 1)
        self.assertIn(SEAT_ERROR, failures[0]["error"])

    def test_g05_saved_team_drives_real_request_analysis_budget_and_notification_total(self):
        preview = self.client.post("/defaults_preview", data=form(
            max_budget="1500", max_budget_scope="per_person",
        )).get_json()
        self.assertIs(preview["ok"], True)
        self.assertEqual(preview["station_summaries"]["who"], "20成人 · business")
        self.assertIn("¥30,000(全员,=单人¥1,500×20)", preview["constraint_summary_text"])
        self.post_subscription(form(max_budget="30000", max_budget_scope="all"))
        loaded, = main.load_file_subscriptions()
        passengers = main._subscription_passengers(loaded)
        self.assertEqual(passengers, ADULTS)
        source = SimpleNamespace(name="juhe", uses_passenger_count=True)
        plan = collection_plan.build_collection_plan(
            subscriptions=[loaded], source_builder=Mock(return_value=([source], [])), include_calendars=False,
        )
        self.assertGreater(plan.unique_count, 0)
        self.assertEqual({key[4] for key in plan.request_keys}, {"20_0_0_0"})
        self.assertEqual(pricing.passenger_rate_sum(passengers, "domestic"), 20)
        self.assertEqual(pricing.budget_to_pp(30000, passengers, "all_passengers_oneway", "domestic"), 1500)
        result = analyzer.analyze_all_flights(
            [quote("MU5001", 1400), quote("MU5002", 1600)],
            user_preferences=main.subscription_preferences(loaded), hard_constraints=loaded["hard_constraints"],
        )
        self.assertEqual({row["flight_combo"] for row in result["roundtrip_candidate_flights"]}, {"MU5001"})
        rejected, = result["excluded_flights"]
        self.assertEqual(
            (rejected["flight_combo"], rejected["filter_reason_code"]),
            ("MU5002", "超过最高可接受价格(全员单程 ¥32,000 > ¥30,000)"),
        )
        with (patch.object(notifier, "get_last_push_price", return_value=None),
              patch.object(notifier, "get_last_push_snapshot", return_value=None)):
            payload = notifier.build_notification_payload(
                result, subscription=loaded, price_history=[],
                route_info={"origin": "PVG", "destination": "PEK", "depart_date": DEPART,
                            "route_type": "domestic", "round_trip": False},
            )
        self.assertEqual(payload["travel_profile"]["passenger_count"], 20)
        self.assertEqual(payload["passenger_pricing"]["passengers"], ADULTS)
        self.assertEqual(payload["passenger_pricing"]["total_price"], 28000)
        self.assertEqual(payload["passenger_pricing"]["main"]["total"], 28000)

    def test_g06_full_editor_projects_old_and_new_team_sizes_and_preserves_identity_on_repost(self):
        for old in (False, True):
            saved = self.post_subscription(form(ux2_concept_form="true", round_trip="true", return_date="2099-12-14"))
            if old:
                saved = legacy_team(saved)
                entries = [saved if row["subscription_id"] == saved["subscription_id"] else row for row in self.saved()]
                self.path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
            uid = saved["subscription_id"]
            response = self.client.get("/settings?edit=" + uid)
            self.assertEqual(response.status_code, 200)
            rendered = response.get_data(as_text=True)
            for field in ("adult_count", "team_passenger_count"):
                self.assertRegex(rendered, rf'<input[^>]*name="{field}"[^>]*value="20"')
            self.assertEqual(rendered.count("<details "), 4)
            rebuilt = self.post_subscription(r63.projected(dict(saved, _index=uid)))
            self.assertEqual(rebuilt["subscription_id"], uid)
            before, after = (main.normalize_subscription(row) for row in (saved, rebuilt))
            self.assertEqual(without_storage_identity(after), without_storage_identity(before))
            self.assertEqual(constraint_fingerprint(after), constraint_fingerprint(before))
        source = form_pages.FORM_PAGE_TEMPLATE
        self.assertEqual(form_pages.VISIBILITY_CONTRACTS, {
            "passenger-profile", "notification-email", "business-scenario", "transfer-details", "mixed-cabin",
        })
        self.assertEqual(source.count("element.hidden ="), 6)
        self.assertIn("function syncBusinessTeamAdults(source)", source)
        self.assertIn("field('team_passenger_count')?.addEventListener", source)
        self.assertIn("field('adult_count')?.addEventListener", source)
        self.assertIn("syncBusinessTeamAdults('initial')", source)


class FrozenContracts(unittest.TestCase):
    def test_g07_protected_lf_bytes_eof_and_r63_r64_r66_guards_are_exact(self):
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), sha256(raw).hexdigest()), expected, name)
        for name, tail in (("analyzer.py", 7), ("web_form.py", 1), ("form_structure.py", 1)):
            raw = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(raw) - len(raw.rstrip("\n")), tail, name)
        r63.TestTrack4Guards("test_g09_protected_files_scoped_ast_locks_and_handoff_chain_are_exact").debug()
        r64.TestTrack4Guards("test_g07_protected_files_r63_guard_chain_and_sqlite_connect_registry_remain_exact").debug()
        r66.TestTrack4Guards("test_g07_r63_r64_r65_and_ux_guard_suites_remain_green_and_unmodified_ast_locks_hold").debug()
        r66.TestTrack4Guards("test_g08_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()
