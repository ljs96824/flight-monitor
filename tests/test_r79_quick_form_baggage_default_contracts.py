"""R79: an omitted checked-baggage preference is not a fare requirement."""

import ast
import json
import logging
import os
import re
import tempfile
import unittest
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

if not logging.getLogger().handlers:
    logging.getLogger().addHandler(logging.NullHandler())

import analyzer
import config_loader
import main
import notifier
import storage
import web_form
from test_form_ux3_two_pages import _FormSubmissionParser
from web_test_utils import enable_csrf
from werkzeug.datastructures import MultiDict


ROOT = Path(__file__).resolve().parents[1]
PROTECTED = {
    "main.py": (196217, "341389ebe037cc5e6fb431e00068412dc530722989419d0c6c94fa22174f069c"),
    "analyzer.py": (582281, "b3c920c3115ff5c347d511cffff9f225fc2bcaec3c4d0d5d0a5a7964e6957213"),
    "notifier.py": (673917, "bbaaa1c8c8209e003583f4cabffe03444881e271bc98544d3ab8c48d5093afd8"),
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "form_concepts.py": (37206, "cf535034c4242c291b6cf1f66c7335497e0fb2e4ecbf238492662b6621e1e9b6"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "constraint_summary.py": (3595, "ab7a1505ff953891c7959e7e2412bc3ce7f93f93732e48c7557f5d43ebb3752b"),
    "constraint_fingerprint.py": (11459, "b396aef5431cc976754bab2a5a2474641b78d38002844a808521b2f228c415a9"),
    "cabin_allocation.py": (7001, "4ff642a4a69e2775ba9588114046817a947242e0a8648a561d6217f81c0e87fc"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "mixed_cabin.py": (12079, "cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2"),
    "price_estimator.py": (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (27157, "aeb80b0ed6de7f4d998e1989ea92e1ad41971178ee483f638730617d634f719e"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
}

SCOPE_HASHES = {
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
        "quick_update_subscription": "84a39f85a119063e6ba76914d71d21205586271c9b7ac20bf6f168b4174c10a1"
    },
    "form_structure.py": {
        "_resolve_form_origin": "d8a980fe266ee032553cd387c30a9f78306fc0d7d315c03421ee397df26280b3",
        "_route_summary": "39164ccfd5c846a62a2cf3060fed94e5e8dcef9f00ee750d3dd31f03f4be40bc",
        "_short_transfer_value": "662f836b02e44eedee9956ccc4e046da1cb414ebc921adb8800660905b01cccc",
        "subscription_to_form_values": "431d1b2ecaa68bd1ec2843135fd6b4267aa178147ce52b22759fec8ea9255c8f"
    }
}


def digest(raw):
    return len(raw), sha256(raw).hexdigest()


def quick_form(**values):
    return MultiDict({
        "form_page": "quick", "monitor_mode": "quick", "origin_select": "上海",
        "destination": "大阪", "depart_date": "2026-12-20", "travel_scenario": "tourism",
        **values,
    })


def domestic_flight(number, baggage):
    return {
        "flight_combo": number, "airlines": ["中国东方航空"], "airline": "中国东方航空",
        "departure_airport": "PVG", "arrival_airport": "PEK", "route_type": "domestic",
        "departure_date": "2099-10-01", "departure_time": "10:00", "arrival_time": "12:30",
        "route_summary": "PVG-PEK", "total_duration_min": 150, "stops": 0, "layovers": [],
        "price": 800, "currency": "CNY", "cabin_class": "economy", "source": "synthetic",
        "segments": [{
            "flight_no": number, "airline": "中国东方航空", "carrier_code": "MU",
            "dep_airport": "PVG", "arr_airport": "PEK",
            "dep_time": "2099-10-01 10:00", "arr_time": "2099-10-01 12:30",
        }],
        "has_baggage_info": True,
        "fare_rules": {"baggage": baggage, "applicable_to_current_quote": True},
    }


def analyze_domestic(sub):
    prefs = main.subscription_preferences(main.normalize_subscription(sub))
    # A bare missing rule is pending confirmation, not evidence of ineligibility.
    flights = [
        domestic_flight("MU791", {"included": False, "can_purchase": False}),
        domestic_flight("MU792", {"included": True, "checked_kg": 20}),
    ]
    return analyzer.analyze_all_flights(flights, user_preferences=prefs)


class QuickFormBaggageContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "subscriptions.json"
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1", MANAGEMENT_AUTH_REQUIRED="0"))
        self.enterContext(patch("socket.create_connection", side_effect=AssertionError("R79 must remain offline")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("R79 must remain offline")))
        for module, field, path in (
            (web_form, "SUBSCRIPTIONS_PATH", self.path),
            (web_form, "FEEDBACK_PATH", root / "feedback.json"),
            (web_form, "PAGE_PAYLOADS_DIR", root / "payloads"),
            (main, "SUBSCRIPTIONS_PATH", self.path),
            (config_loader, "RUNTIME_CONFIG_PATH", root / "runtime_config.yaml"),
            (storage, "DB_PATH", root / "prices.db"),
        ):
            self.enterContext(patch.object(module, field, path))
        self.enterContext(patch.object(web_form, "load_calendar", return_value={}))
        self.enterContext(patch.object(web_form, "start_background_collection", return_value=None))
        self.enterContext(patch.object(analyzer, "get_target_history", return_value=[]))
        self.enterContext(patch.object(analyzer, "get_latest_alternatives", return_value=[]))
        self.enterContext(patch.dict(web_form.app.config, TESTING=True))
        self.client = web_form.app.test_client()
        enable_csrf(self.client)

    def page(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def form(self, path):
        html = self.page(path)
        if path == "/":
            self.assertNotIn('name="baggage"', html)
        if path.startswith("/settings?edit="):
            self.assertIn('name="monitor_mode" value="quick"', html)
        match = re.search(r'<form id="subscription-form".*?</form>', html, re.S)
        self.assertIsNotNone(match)
        parser = _FormSubmissionParser()
        parser.feed(match.group())
        parser.close()
        data = MultiDict(parser.items)
        if path == "/":
            self.assertNotIn("baggage", data)
        else:
            self.assertRegex(match.group(), r'<select [^>]*name="baggage"')
            self.assertEqual(data.getlist("baggage"), ["unknown"])
        if path in ("/", "/settings"):
            data["origin_select"] = "上海"
            data["destination"] = "大阪"
            data["depart_date"] = "2026-12-20"
            data["round_trip"] = "false"
        return data

    def subscribe(self, data):
        response = self.client.post("/subscribe", data=data)
        self.assertEqual(response.status_code, 302)
        records = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(records), 1)
        return records[0]

    def preview(self, form):
        response = self.client.post("/defaults_preview", data=form)
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIs(payload["ok"], True)
        self.assertFalse(self.path.exists())
        return payload

    def test_g01_quick_page_html_submission_omits_baggage_and_defaults_to_unknown_across_layers(self):
        submitted = self.form("/")
        sub = web_form.build_subscription(submitted)
        norm = main.normalize_subscription(sub)
        self.assertEqual(sub["monitor_mode"], "quick")
        for item in (sub, norm):
            self.assertEqual(item["hard_constraints"]["baggage"], "unknown")
            self.assertIs(item["constraints"]["checked_baggage_required"], False)
        self.assertEqual(norm["need_baggage"], "unknown")
        self.assertIs(analyzer.is_checked_baggage_required(main.subscription_preferences(norm)), False)

    def test_g02_omitted_or_blank_baggage_normalizes_to_unknown_without_deriving_need_baggage_companion_constraint(self):
        for mode, page in (("quick", "quick"), ("precise", "full")):
            for baggage in (None, "", "   "):
                form = quick_form(form_page=page, monitor_mode=mode, derive_companion_constraints="true")
                if baggage is not None:
                    form["baggage"] = baggage
                sub = web_form.build_subscription(form)
                self.assertEqual(sub["hard_constraints"]["baggage"], "unknown", (mode, baggage))
                self.assertIs(sub["constraints"]["checked_baggage_required"], False)
                for section in ("preferences", "soft_preferences"):
                    self.assertNotIn("need_baggage", sub[section]["companion_constraints"])

    def test_g03_quick_defaults_preview_aligns_station_summary_soft_defaults_and_constraint_summary(self):
        payload = self.preview(quick_form())
        self.assertIn("行李待确认", payload["station_summaries"]["flight_preferences"])
        self.assertIn("优先含托运行李方案", payload["defaults_applied"])
        self.assertNotIn("必须含托运", payload["constraint_summary"])
        self.assertNotIn("必须含托运", payload["constraint_summary_text"])
        chips_by_field = {chip["field"]: chip for chip in payload["chips"]}
        self.assertEqual(chips_by_field["baggage"]["label"], "需托运")
        self.assertEqual(chips_by_field["baggage"]["source"], "defaults_applied")

    def test_g04_quick_subscribe_success_and_settings_edit_roundtrip_preserve_unknown_and_allow_explicit_upgrade(self):
        saved = self.subscribe(self.form("/"))
        uid = saved["subscription_id"]
        self.assertEqual(saved["hard_constraints"]["baggage"], "unknown")
        self.assertIs(saved["constraints"]["checked_baggage_required"], False)
        summary = web_form.build_success_summary(saved)
        self.assertNotIn("不含免费托运的方案", summary["exclusions"])
        self.assertIn("优先含托运行李方案", summary["defaults_applied"])
        self.assertNotIn("不含免费托运的方案", self.page(f"/success?subscription_id={uid}"))
        edit = self.form(f"/settings?edit={uid}")
        self.assertEqual(edit["monitor_mode"], "quick")
        unchanged = self.subscribe(edit.copy())
        self.assertEqual(unchanged["subscription_id"], uid)
        self.assertEqual(unchanged["hard_constraints"]["baggage"], "unknown")
        self.assertIs(unchanged["constraints"]["checked_baggage_required"], False)
        edit["baggage"] = "required"
        upgraded = self.subscribe(edit)
        self.assertEqual(upgraded["subscription_id"], uid)
        self.assertEqual(upgraded["hard_constraints"]["baggage"], "required")
        self.assertIs(upgraded["constraints"]["checked_baggage_required"], True)

    def test_g05_quick_omitted_baggage_does_not_trigger_r37_hard_baggage_exclusion_in_analyzer(self):
        sub = web_form.build_subscription(quick_form(destination="北京", depart_date="2099-10-01"))
        result = analyze_domestic(sub)
        self.assertNotIn("MU791", [f["flight_combo"] for f in result["excluded_flights"]
                                   if f.get("filter_reason_code") == "need_baggage"])
        self.assertCountEqual([f["flight_combo"] for f in result["roundtrip_candidate_flights"]], ["MU791", "MU792"])

    def test_g06_quick_and_full_default_pages_match_on_unknown_while_explicit_baggage_modes_stay_strict(self):
        for path in ("/", "/settings"):
            norm = main.normalize_subscription(web_form.build_subscription(self.form(path)))
            self.assertEqual((norm["hard_constraints"]["baggage"], norm["constraints"]["checked_baggage_required"],
                              norm["need_baggage"]), ("unknown", False, "unknown"), path)
        form = quick_form(destination="北京", depart_date="2099-10-01", baggage="required",
                          derive_companion_constraints="true")
        sub = web_form.build_subscription(form)
        self.assertEqual(sub["hard_constraints"]["baggage"], "required")
        self.assertIs(sub["constraints"]["checked_baggage_required"], True)
        for section in ("preferences", "soft_preferences"):
            self.assertIn("need_baggage", sub[section]["companion_constraints"])
        self.assertIn("不含免费托运的方案", web_form.build_success_summary(sub)["exclusions"])
        self.assertIn("必须含托运", self.preview(form)["constraint_summary"])
        result = analyze_domestic(sub)
        self.assertIn(("MU791", "need_baggage"), [(f["flight_combo"], f.get("filter_reason_code"))
                                                  for f in result["excluded_flights"]])
        self.assertEqual([f["flight_combo"] for f in result["roundtrip_candidate_flights"]], ["MU792"])
        for mode in ("not_needed", "not_required"):
            sub = web_form.build_subscription(quick_form(baggage=mode))
            self.assertEqual(sub["hard_constraints"]["baggage"], mode)
            self.assertIs(sub["constraints"]["checked_baggage_required"], False)

    def test_g07_untouched_protected_files_ast_function_locks_and_eof_newlines_hold(self):
        self.assertEqual(len(PROTECTED), 23)
        for path, expected in PROTECTED.items():
            self.assertFalse(path.startswith("tests/test_r"))
            self.assertEqual(digest((ROOT / path).read_bytes().replace(b"\r\n", b"\n")), expected, path)
        for path, count in (("web_form.py", 1), ("form_structure.py", 1), ("form_pages.py", 1),
                            ("analyzer.py", 7), ("notifier.py", 18), ("main.py", 1)):
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, path)
        for path, count in (("web_form.py", 12), ("form_structure.py", 4)):
            source = (ROOT / path).read_text(encoding="utf-8")
            functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
            self.assertEqual(len(SCOPE_HASHES[path]), count)
            for name, expected in SCOPE_HASHES[path].items():
                text = ast.get_source_segment(source, functions[name])
                self.assertEqual(sha256(text.encode("utf-8")).hexdigest(), expected, name)

    def test_g08_frozen_three_surfaces_and_eleven_form_normalization_baselines_stay_exact(self):
        folder = ROOT / "tests/fixtures"
        payload = json.loads((folder / "frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        email = notifier.render_email(deepcopy(payload))[1]
        push = notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content
        detail = notifier.render_detail_html(deepcopy(payload))
        for text, expected in (
            (email, (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b")),
            (push, (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff")),
            (detail, (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6")),
        ):
            self.assertEqual(digest(text.encode("utf-8")), expected)
        scenarios = json.loads((folder / "form_normalization_baseline_v1.json").read_text(encoding="utf-8"))["scenarios"]
        self.assertEqual(len(scenarios), 11)
        for name, case in scenarios.items():
            for page in ("quick", "full"):
                data = MultiDict(
                    (key, str(item))
                    for key, value in case["form_input"].items()
                    for item in (value if isinstance(value, list) else [value])
                )
                data["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(data))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
