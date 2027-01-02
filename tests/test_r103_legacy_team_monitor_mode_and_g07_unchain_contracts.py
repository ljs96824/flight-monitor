"""Legacy business-team editor projections and independent contract guards."""
import ast
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import importlib
import io
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from werkzeug.datastructures import MultiDict

import analyzer
import collection_plan
from constraint_fingerprint import constraint_fingerprint
import form_structure
import main
import notifier
import plan_tracker
import storage
import test_form_ux3_two_pages as ux
from tests.form_fixture_contract import without_storage_identity
from tests import test_r63_form_validation_and_quick_update_contracts as r63
from tests import test_r67_business_team_passenger_authority_contracts as r67
from tests import test_r82_business_team_conflict_editor_recovery_contracts as r82
import web_form as web


ROOT = Path(__file__).resolve().parents[1]
PROTECTED = {
    "main.py": (201186, "dbf4eedff534dedc1ac4d0656c50063c466edd64b46db259b6f135c8678099e1"),
    "analyzer.py": (585242, "b842d8bda6017f77f5651b5ed65ba1c48c8daf379ec70ec7013aca6ca001b1ae"),
    "notifier.py": (682808, "f34221e0146620cb762110597ba7a294a266c74c83eb1ae4b5b70d4b6bcb8717"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "form_concepts.py": (37206, "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6"),
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "cabin_allocation.py": (7001, "4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "subscription_repository.py": (13893, "504c3aebb6298614323abb1eaddad6e9ebc1cb5735834dbf219227950f4a818d"),
    "delivery_receipts.py": (38699, "260065acb26a2ddab85e62cff920c1040c73df5314a2c1a6d08dbff10d74e15f"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "request_cache.py": (57721, "fe288a274ffab1200beff4bd886fa050ff5a90b5ec4b14ab79e52edb822e4195"),
    "collection_plan.py": (40824, "8f95fa7eb489e3973d56bd3d46749cc11d21c981ad66401936316e17d3afc92e"),
    "price_calendar.py": (32579, "ed826b625b120144faae40c360e883ab6ae09037025a87ed8551ca8124161c00"),
    "sources/duffel_source.py": (20048, "e30a344f7198630ce837ec71de2545720cd11e8b7128ade728c5a875019745ff"),
    "sources/aggregator.py": (70588, "f1620e556c8103cb55f39f08f6c4cb3fb8663910d319f8ad81f0e17332c3841e"),
    "sources/serpapi_source.py": (19543, "48e07f587f350e0961f49f60bb36ab45252c0ec9218f810055cfd83509edf0ba"),
}
LOCKS = {
    "web_form.py": {
        "_is_valid_quick_update": "5d27659ebb3c0a349c9cab54efec87a5f94d52791d142d50696befe6424a46aa",
        "update_subscription_preference": "b9040b59bcf840b4e8cf6be7ac9b4baf9ddac32d29d7698cd33d3d9a991e3f76",
        "parse_int": "1232a68eb11953ca7f94bb776c939a303867ec2e8e9d57aa09ea6acc1305ab2f",
        "parse_strict_non_negative_int": "deeb360b191321220b87f2f70e3bf5e8568660559a0f50dd76d29c99d999bc91",
        "parse_count_alias": "e8fb2db431937ceb071e04eef4056b6f78e138028a502b2bbb4c105e861ddbba",
        "parse_short_transfer_limit": "6a40ee28123e832fac13a624b2060be9566c17587b30bcb3ece15cadd9aa458e",
        "_parse_clock_bound": "628b5b72e3a74931d405002369dd7d0c0a7925392a35855bff8725551f7a0716",
        "_normalize_custom_window_pair": "f1e564828b92940b641ee8e20ed9143030a828704d3064a48ad5437fe995d6b2",
        "_parse_iso_calendar_date": "301094a3ba1b8d1c01e7b92b3ecaa6bc7e73e88fa3e7c93028eea72e54879220",
        "precise_window": "17ee3c198fb793e8b30411a2301fa8fe730f37e807aa6a6bcefd54c39d96ea28",
        "early_morning_allowed_from_windows": "f58594db04926544b83c0b0eedce4dee1e31a9b0cd45d0bc2521720bbc98f81c",
        "build_subscription": "2ba7ea206f41d53c0d0d8686be8fcd3c9b81783b5a07bdcb01536af2bcf0e5be",
        "quick_update_subscription": "84a39f85a119063e6ba76914d71d21205586271c9b7ac20bf6f168b4174c10a1"
    },
    "form_structure.py": {
        "_resolve_form_origin": "d8a980fe266ee032553cd387c30a9f78306fc0d7d315c03421ee397df26280b3",
        "_route_summary": "39164ccfd5c846a62a2cf3060fed94e5e8dcef9f00ee750d3dd31f03f4be40bc",
        "_short_transfer_value": "662f836b02e44eedee9956ccc4e046da1cb414ebc921adb8800660905b01cccc"
    },
    "main.py": {
        "_notification_tcurve": "fdf270638c3a9e566b39aaf584534881366b83dc29bdfc5e23e62cdd8978301a",
        "_notification_forecast": "c443006b7c9692459a8cb2afa72ef7aa9a075f576ce899336c9a855fbed3623f",
        "_notification_provenance_context": "0062d35fd0b7f64e6d8f2b9b5b9e48ee34fd6f1c8b29f4cb8e018f3600be4bba",
        "_deliver_notification": "99b6c2c75fe05845b4a2c9a9c4aa1d3f48ebceecd27baf4289f4a8a9716248bf",
        "_process_scheduled_subscription": "62049ca63069c7146bc2705f65677e54060d94399d7969a3dc3374e275bfebb7",
        "load_file_subscriptions": "0fd28d630849bf786d7a892fd90bc3a1ff3e4a0d9a32a513d45a98a0e161f390"
    }
}
FAMILY = dict(adult_count="18", child_count="1", elderly_count="1")
MIXED = dict(cabin_arrangement="mixed", business_seats="2", economy_seats="18")
CUSTOM = dict(shared_departure_window_start="08:30", shared_departure_window_end="12:45",
              airline_policy="exclude_airlines", exclude_airlines="MU")
CLEANED = {*range(64, 78), *range(84, 88)}


def business_record(**fields):
    return web.build_subscription(r67.form(ux2_concept_form="true", **fields))


class LegacyTeamContracts(r63.FormContract):
    def setUp(self):
        super().setUp()
        root = self.path.parent
        for module, name, path in (
            (main, "SUBSCRIPTIONS_PATH", self.path),
            (main, "RUNTIME_SETTINGS_PATH", root / "absent.yaml"),
            (collection_plan, "RUNTIME_CONFIG_PATH", root / "absent.yaml"),
            (storage, "DB_PATH", root / "prices.db"),
            (plan_tracker, "DEFAULT_DATA_DIR", root / "plans"),
        ):
            self.enterContext(patch.object(module, name, path))
        for target in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError(target)))
        for module in (web, main, storage, analyzer, notifier):
            self.enterContext(patch.object(module, "safe_log"))
        self.enterContext(patch.object(analyzer, "get_target_history", return_value=[]))
        self.enterContext(patch.object(analyzer, "get_latest_alternatives", return_value=[]))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def edit(self, record):
        uid = record.setdefault("subscription_id", str(uuid4()))
        self.path.write_text(json.dumps([record], ensure_ascii=False), encoding="utf-8")
        before = self.path.read_bytes()
        link = "/settings?edit=" + uid
        redirect = self.client.get("/?edit=" + uid)
        self.assertEqual((redirect.status_code, redirect.location), (302, link))
        response = self.client.get(link)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.path.read_bytes(), before)
        html = response.get_data(as_text=True)
        fields = r82.submission(html)
        self.assertEqual(fields["subscription_index"], uid)
        return html, fields

    def save_edit(self, fields, count, team):
        uid = fields["subscription_index"]
        response = self.client.post("/subscribe", data=fields)
        self.assertEqual((response.status_code, response.location), (302, "/success?subscription_id=" + uid))
        saved, = self.saved()
        self.assertEqual(saved["subscription_id"], uid)
        self.assertEqual(saved["monitor_mode"], "precise")
        self.assertEqual(saved["basic"]["passenger_count"], count)
        for name in ("hard_constraints", "constraints"):
            self.assertEqual(saved[name]["team_passenger_count"], team)
        failures = []
        records = main.load_file_subscriptions(failures=failures)
        self.assertEqual(failures, [])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["subscription_id"], uid)
        return saved

    def assert_who(self, who, family):
        if family:
            self.assertIn("18成人 + 1儿童 + 1老人", who)
            self.assertEqual(sum(map(int, re.findall(r"(\d+)(?:成人|儿童|老人|婴儿)", who))), 20)
        else:
            self.assertIn("20成人", who)

    def test_g01_subscription_to_form_values_aligns_missing_monitor_mode_for_legacy_business_teams_only(self):
        current = business_record()
        flat = dict(team_passenger_count=20, travel_scenario="business", passenger_count=1)
        tourism = dict(flat, travel_scenario="tourism")
        for record, family in (
            (current, False), (r67.legacy_team(current), False), (business_record(**FAMILY), True),
            (flat, False), (dict(constraints={"team_passenger_count": 20},
                                 preferences={"travel_scenarios": ["business"]}), False),
            (dict(tourism, same_day_round_trip=True), False),
            (dict(tourism, invoice_needed=True, route_type="domestic"), False),
            (dict(tourism, trip_natures=["meeting"]), False),
        ):
            for mode in ({}, {"monitor_mode": None}, {"monitor_mode": ""}, {"monitor_mode": "   "}):
                raw = {k: v for k, v in record.items() if k != "monitor_mode"} | mode
                values = form_structure.subscription_to_form_values(raw)
                self.assertEqual(values["monitor_mode"], "precise")
                self.assertEqual(values["adult_count"], 18 if family else 20)
                self.assertEqual((values["passenger_count"], values["team_passenger_count"]), (20, 20))
                self.assert_who(form_structure.summarize_stations(values)["who"], family)
                expanded = form_structure.edit_expanded_sections(values, editing=True)
                self.assertEqual(expanded, form_structure.edit_expanded_sections(
                    form_structure.subscription_to_form_values(dict(raw, monitor_mode="precise")), editing=True))
        for raw in (dict(current, monitor_mode="quick"), tourism, {}, dict(flat, team_passenger_count=0)):
            values = form_structure.subscription_to_form_values(raw)
            self.assertEqual(values["monitor_mode"], "quick")
            self.assertEqual(form_structure.edit_expanded_sections(values, editing=True), [])

    def test_g02_full_settings_edit_get_preview_and_repost_preserve_precise_and_20_person_team_without_drift(self):
        for kind, extras in (("current", {}), ("legacy", {}), ("family", FAMILY),
                             ("mixed", MIXED), ("custom", CUSTOM)):
            record = business_record(**extras)
            if kind == "legacy":
                record = r67.legacy_team(record)
            record.pop("monitor_mode")
            html, fields = self.edit(record)
            self.assertEqual(fields["monitor_mode"], "precise")
            self.assertEqual(fields["team_passenger_count"], "20")
            self.assertEqual(fields["adult_count"], "18" if kind == "family" else "20")
            if kind == "family":
                self.assertEqual((fields["child_count"], fields["elderly_count"]), ("1", "1"))
            if kind == "mixed":
                self.assertEqual((fields["business_seats"], fields["economy_seats"]), ("2", "18"))
            if kind == "custom":
                for key in ("shared_departure_window_start", "shared_departure_window_end", "exclude_airlines"):
                    self.assertEqual(fields[key], CUSTOM[key])
            dom = ux._Dom()
            dom.feed(html)
            group, = [d for d in dom.attributes(tag="details") if d.get("id") == "group-business-travel"]
            self.assertIn("open", group)
            self.assertNotIn("hidden", group)
            preview = self.client.post("/defaults_preview", data=fields).get_json()
            self.assertIs(preview["ok"], True)
            self.assert_who(preview["station_summaries"]["who"], kind == "family")
            saved = self.save_edit(fields, 20, 20)
            before, after = map(main.normalize_subscription, (record, saved))
            self.assertEqual(without_storage_identity(after), without_storage_identity(before), kind)
            self.assertEqual(constraint_fingerprint(after), constraint_fingerprint(before), kind)

    def test_g03_conflicting_and_malformed_legacy_teams_missing_monitor_mode_stay_precise_and_fail_closed_on_unfixed_repost(self):
        for kind, token, cue in (
            ("adult", 20, r67.ADULT_ERROR), ("composition", 20, r67.COMPOSITION_ERROR),
            ("total", 20, r82.TOTAL_ERROR), ("seats", 20, r67.SEAT_ERROR),
            *(("bad", bad, r82.TEAM_ERROR) for bad in ("abc", 1.5, True, -2)),
        ):
            for mode in ({}, {"monitor_mode": None}, {"monitor_mode": ""}):
                record = r82.team_record(kind, token)
                record.pop("monitor_mode")
                html, fields = self.edit(record | mode)
                self.assertIn('<div class="server-error" role="alert">' + cue, html)
                before = self.path.read_bytes()
                self.start.reset_mock()
                response = self.client.post("/subscribe", data=fields)
                self.assertEqual(response.status_code, 400, kind)
                self.assertEqual(fields["monitor_mode"], "precise")
                self.assertEqual(self.path.read_bytes(), before)
                self.start.assert_not_called()
                if kind == "seats":
                    fields["cabin_allocation_ui"] = "types"
                    fields.setlist("cabin_business_types", ["adult"])
                elif kind == "composition":
                    fields["adult_count"] = "18"
                elif kind == "bad":
                    fields["team_passenger_count"] = "20"
                else:
                    fields["adult_count"] = "20"
                self.save_edit(fields, 20, 20)

    def test_g04_client_script_sync_and_exit_business_work_on_edited_legacy_team_missing_monitor_mode(self):
        for actions, expected, count, team in (
            ([("team_passenger_count", "15")], ["15"], 15, 15),
            ([r82.BUSINESS, r82.TOURISM], ["1", "1"], 1, None),
        ):
            record = business_record()
            record.pop("monitor_mode")
            html, fields = self.edit(record)
            posted = r82.TeamEditorContracts.drive(self, html, actions, expected)
            self.assertEqual(fields["monitor_mode"], "precise")
            self.assertEqual(posted["adult_count"], str(count))
            self.save_edit(posted, count, team)

    def test_g05_saved_edited_legacy_team_drives_20_passenger_collection_plan_analysis_and_notification_totals(self):
        record = business_record()
        record.pop("monitor_mode")
        _, fields = self.edit(record)
        fields["max_budget"] = "30000"
        fields["max_budget_scope"] = "all"
        fields["price_strategy"] = "explicit"
        self.save_edit(fields, 20, 20)
        loaded, = main.load_file_subscriptions()
        passengers = main._subscription_passengers(loaded)
        self.assertEqual(passengers, r67.ADULTS)
        source = SimpleNamespace(name="juhe", uses_passenger_count=True)
        plan = collection_plan.build_collection_plan(
            subscriptions=[loaded], source_builder=Mock(return_value=([source], [])), include_calendars=False,
        )
        self.assertGreater(plan.unique_count, 0)
        self.assertEqual({key[4] for key in plan.request_keys}, {"20_0_0_0"})
        result = analyzer.analyze_all_flights(
            [r67.quote("MU5001", 1400), r67.quote("MU5002", 1600)],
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
                route_info={"origin": "PVG", "destination": "PEK", "depart_date": r67.DEPART,
                            "route_type": "domestic", "round_trip": False},
            )
        self.assertEqual(payload["travel_profile"]["passenger_count"], 20)
        self.assertEqual(payload["passenger_pricing"]["passengers"], r67.ADULTS)
        self.assertEqual(payload["passenger_pricing"]["total_price"], 28000)
        self.assertEqual(payload["passenger_pricing"]["main"]["total"], 28000)

    def run_checks(self, *checks):
        result = unittest.TestSuite(checks).run(unittest.TestResult())
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped), (len(checks), [], [], []))

    def test_g06_historical_r64_to_r103_g07_guards_are_unchained_test_free_and_preserve_method_inventory(self):
        guards = []
        for number in range(64, 104):
            path, = (ROOT / "tests").glob(f"test_r{number}_*.py")
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            module = importlib.import_module("tests." + path.stem)
            # Include inherited / unpacked keys, but not unrelated test_runtime_* guards.
            for key in getattr(module, "PROTECTED", {}):
                self.assertNotRegex(Path(key).name, r"^test_r\d+", path.name)
            aliases = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    for alias in node.names:
                        if re.search(r"\btest_r\d+", alias.name) or re.search(r"\btest_r\d+", getattr(node, "module", "")):
                            aliases.add(alias.asname or alias.name)
            methods = [(cls.name, member) for cls in tree.body if isinstance(cls, ast.ClassDef)
                       for member in cls.body if isinstance(member, ast.FunctionDef) and member.name.startswith("test_")]
            for cls_name, method in methods:
                if not method.name.startswith("test_g07"):
                    continue
                for attr in (n for n in ast.walk(method) if isinstance(n, ast.Attribute)):
                    self.assertNotIn(attr.attr, ("loadTestsFromName", "loadTestsFromNames"), path.name)
                    if attr.attr in ("PROTECTED", "__file__"):
                        self.fail(f"{path.name}: {ast.unparse(attr)}")
                    if attr.attr == "debug":
                        self.assertFalse(any(isinstance(n, ast.Name) and n.id in aliases
                                             for n in ast.walk(attr.value)), path.name)
                        self.assertNotRegex(ast.unparse(attr.value), r"\b(?:test_)?r\d+\b", path.name)
                if number in CLEANED:
                    guards.append(getattr(module, cls_name)(method.name))
            if number in CLEANED:
                self.assertEqual(sorted(fn.name[:8] for _, fn in methods),
                                 [f"test_g{i:02d}" for i in range(1, 8 if number == 67 else 9)], path.name)
                self.assertFalse(any(isinstance(n, ast.Attribute) and n.attr == "sub" + "Test"
                                     for n in ast.walk(tree)), path.name)
        self.assertEqual(len(guards), 18)
        self.run_checks(*guards)

    def test_g07_scoped_protected_modules_eof_ast_no_live_api_and_sqlite_contracts_hold(self):
        from test_email_no_live_api_sink import EmailNoLiveApiSinkContractTest
        from test_pushplus_no_live_api_sink import PushPlusNoLiveStaticContractTest
        from test_sqlite_connection_lifecycle import SqliteConnectionLifecycleContractTest

        self.assertEqual(len(PROTECTED), 18)
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in (("form_structure.py", 1), ("web_form.py", 1), ("form_pages.py", 1),
                            ("main.py", 1), ("analyzer.py", 7), ("notifier.py", 18)):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, name)
        self.assertEqual(sum(map(len, LOCKS.values())), 22)
        for name, locks in LOCKS.items():
            source = (ROOT / name).read_text(encoding="utf-8-sig")
            nodes = {fn.name: fn for fn in ast.parse(source).body if isinstance(fn, ast.FunctionDef)}
            for fn, expected in locks.items():
                segment = ast.get_source_segment(source, nodes[fn])
                self.assertEqual(hashlib.sha256(segment.encode("utf-8")).hexdigest(), expected, fn)
        self.run_checks(
            EmailNoLiveApiSinkContractTest("test_scope_comment_and_first_business_statement_are_exact"),
            PushPlusNoLiveStaticContractTest("test_gate_is_first_business_statement_and_branch_is_fixed"),
            PushPlusNoLiveStaticContractTest("test_pushplus_network_gateway_call_graph_is_exact"),
            SqliteConnectionLifecycleContractTest("test_production_direct_connect_points_match_frozen_registry"),
        )

    def test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_hold(self):
        from tests.test_return_phase_processing import ReturnPhaseProcessingTest

        fixtures = ROOT / "tests/fixtures"
        payload = json.loads((fixtures / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        expected = {
            "email": (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b"),
            "pushplus": (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff"),
            "detail": (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6"),
        }
        email = notifier.render_email(deepcopy(payload))[1]
        push = notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content
        detail = notifier.render_detail_html(deepcopy(payload))
        for name, text in (("email", email), ("pushplus", push), ("detail", detail)):
            self.assertEqual((len(text.encode("utf-8")), hashlib.sha256(text.encode("utf-8")).hexdigest()), expected[name], name)

        baseline = json.loads((fixtures / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))
        self.assertEqual(len(baseline["scenarios"]), 11)
        for name, case in baseline["scenarios"].items():
            for page in ("quick", "full"):
                form = MultiDict((key, str(item)) for key, value in case["form_input"].items()
                                 for item in (value if isinstance(value, list) else [value]))
                form["form_page"] = page
                actual = main.normalize_subscription(web.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        self.run_checks(ReturnPhaseProcessingTest("test_normal_roundtrip_baseline"))
