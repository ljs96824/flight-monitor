"""R78: a transfer may explain a no-direct result, never satisfy it."""

import ast
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
import inspect
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import analyzer
import config_loader
import notifier
import storage


ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "未找到直飞航班，以下为中转参考方案"
PROTECTED = {
    "main.py": (196457, "ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26"),
    "notifier.py": (674919, "58a51f785ac5b25af87e3fe75ce087a82484d1bc6584293072b6db7c31d05149"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "form_pages.py": (77998, "f31bdae72b720ef10b19363374626197da2964501e71a7c131b75c6d9a01ee02"),
    "domestic_fare_rules.py": (8262, "73db405733a106a9fde5592d501e6b6cc94535986f1d7026193140c237bb1e44"),
    "mixed_cabin.py": (12079, "cca0d2a74398d924cc95774b9556aa4f7276b1aef020ecd3b846f16bb5260ce2"),
    "price_estimator.py": (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "email_notifier.py": (12567, "9be9f9125039e5267b53040b0eb6b5e06d71f78d080ab56f9121c4e5390d1d89"),
    "delivery_receipts.py": (28106, "e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "storage.py": (47792, "551a7a08964f49dc93e60eb25a6c9b78519b1244805d4408ae47b9a88673f4c3"),
    "observations_store.py": (19506, "64ed00efd4072e8cb458d28f5f8380ea0579151b87a8eea1605da050df3f8ae6"),
    "collection_plan.py": (40824, "855215c759e4d93145ef0f82dd6d4895faeedc3bd50e3806920c5aa85c897f82"),
    "basket_collect.py": (40997, "9cf7a3b99e75cae4d6dc7438ef59fb4fe2592b51c2ec1b32d73cd9d56539a231"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
}


def digest(raw):
    return len(raw), sha256(raw).hexdigest()


def source_tree(round_number):
    path, = (ROOT / "tests").glob(f"test_r{round_number}_*.py")
    return ast.parse(path.read_text(encoding="utf-8"))


def literal(tree, name):
    return next(ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == name)


def flight(number="MU781", *, direct=False, wait=150, via=("WUH", "WUH"),
           departure="09:00", arrival="14:30", airline="China Eastern", inbound=False, **extra):
    origin, destination, day = ("PEK", "PVG", "2030-05-06") if inbound else ("PVG", "PEK", "2030-05-01")
    legs = [(number, origin, destination, departure, arrival)] if direct else [
        (number, origin, via[0], departure, "10:30"),
        (number[:2] + "802", via[1], destination, "13:00", arrival),
    ]
    segments = [
        dict(flight_no=code, airline=airline, carrier_code=code[:2], dep_airport=dep, arr_airport=arr,
             dep_time=f"{day} {start}", arr_time=f"{day} {end}")
        for code, dep, arr, start, end in legs
    ]
    return {
        "flight_combo": number, "airlines": [airline], "airline": airline, "price": 800,
        "currency": "CNY", "cabin_class": "economy", "source": "synthetic", "data_source": "synthetic",
        "route_type": "domestic", "departure_airport": origin, "arrival_airport": destination,
        "route_summary": f"{origin}-{destination}", "departure_date": day,
        "departure_time": departure, "arrival_time": arrival, "total_duration_min": 150 if direct else 330,
        "stops": 0 if direct else 1, "segments": segments,
        "layovers": [] if direct or wait is None else [
            dict(airport=via[0], next_airport=via[1], wait_minutes=wait)
        ],
        **extra,
    }


def numbers(rows):
    return [row["flight_combo"] for row in rows]


class DirectFallbackContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root / "absent.yaml"))
        self.enterContext(patch.object(storage, "DB_PATH", root / "prices.db"))
        for key, value in (("get_last_push_price", None), ("get_last_push_snapshot", None),
                           ("track_plan_status", {})):
            self.enterContext(patch.object(notifier, key, return_value=value))
        self.enterContext(redirect_stdout(io.StringIO()))

    def assert_references(self, rows, preferences, expected):
        before = deepcopy((rows, preferences))
        kept, excluded, summary = analyzer._apply_user_preferences(rows, preferences)
        self.assertEqual(kept, [], preferences)
        self.assertEqual((rows, preferences), before)
        self.assertIs(summary["fallback"], bool(expected), preferences)
        self.assertEqual(numbers(summary["reference_flights"]), expected, preferences)
        for row in summary["reference_flights"]:
            for key in ("reference_only", "preference_reference", "no_direct_fallback_reference"):
                self.assertIs(row[key], True)
            self.assertEqual(row["filter_reason_code"], "no_direct_flights_transfer_reference")
            self.assertEqual(row["reference_reason"], MESSAGE)
            self.assertEqual(row["preference_notes"].count(MESSAGE), 1)
        if expected:
            self.assertEqual(summary["fallback_reason"], "no_direct_flights")
            self.assertEqual(summary["message"], MESSAGE)

        result = analyzer.analyze_all_flights(rows, user_preferences=preferences)
        self.assertEqual((rows, preferences), before)
        self.assertEqual(result["error"], "no_flights")
        self.assertEqual(result["preference_summary"], summary)
        for key in ("all_flights", "roundtrip_candidate_flights", "recommendations",
                    "recommended_plans", "economy_recommendations"):
            self.assertEqual(result[key], [], key)
        self.assertNotEqual(result["low_price_alert_state"], "triggered")
        self.assertEqual(numbers(result["reference_flights"]), expected)
        return result, excluded

    def test_g01_no_direct_fallback_never_pollutes_kept_usable_recommendations_or_low_price_pool(self):
        for key in ("direct_only", "transfer_policy"):
            for mode in ("must", "direct_only", "must_direct"):
                for strategy in ("explicit", "low_price_alert"):
                    prefs = {key: mode, "target_price": 950, "budget_strategy": strategy}
                    result, excluded = self.assert_references(
                        [flight(preference_notes=["原始备注", MESSAGE])], prefs, ["MU781"])
                    self.assertEqual(excluded[0]["exclude_reason"], "用户设置必须直飞")
                    self.assertIn("原始备注", result["reference_flights"][0]["preference_notes"])
                    route = dict(origin="PVG", destination="PEK", depart_date="2030-05-01",
                                 route_type="domestic", round_trip=False)
                    payload = notifier.build_notification_payload(
                        result, route_info=route, subscription=prefs, price_history=[])
                    self.assertEqual(payload["push_type"], "无符合方案·备选参考")
                    self.assertEqual(payload["recommended_plans"], [])
                    self.assertEqual(payload["purchase_budget_decision"]["status"], "not_applicable")
                    self.assertEqual(payload["alternative_plans"], [])
                    self.assertEqual(payload["adjustment_required_plans"], [])
                    self.assertEqual(payload["single_leg_rejections"], [])
                    self.assertEqual([item["flight"]["flight_combo"] for item in payload["same_day_alternatives"]], ["MU781"])
                    self.assertEqual([item["flight_combo"] for item in payload["excluded_plans"]], ["MU781"])
                    self.assertEqual(payload["excluded_plans"][0]["reason"], "用户设置必须直飞")

    def test_g02_pre_direct_hard_gates_time_airline_lcc_and_budget_never_leak_into_no_direct_references(self):
        good = flight()
        lcc = flight("AK781", airline="AirAsia")
        early = flight("MU782", departure="07:00")
        blocked = flight("CA783", airline="Air China")
        over = flight("MU784", price=1100)
        custom = dict(time_preference_mode="custom", departure_time_windows=[["08:00", "10:00"]])
        cases = [
            (good, [early, blocked, lcc, over], dict(**custom, exclude_airlines=["Air China"],
                                                      airline_policy="no_lcc", max_budget=1000)),
            (good, [early], dict(time_preference_mode="legacy", departure_time_policy="daytime")),
            (good, [lcc], dict(lcc_policy="exclude_lcc")),
            (lcc, [good], dict(lcc_policy="lcc_only")),
            (good, [over], dict(max_budget_scope="per_person", max_budget=1000, passengers={"adult": 2})),
            (good, [over], dict(max_budget_scope="all", max_budget=2000, passengers={"adult": 2})),
        ]
        for valid, invalid, options in cases:
            prefs = dict(direct_only="must", **options)
            self.assert_references([valid, *invalid], prefs, [valid["flight_combo"]])
            self.assert_references(invalid, prefs, [])

    def test_g03_transfer_duration_overnight_and_self_transfer_hard_gates_enforced_on_no_direct_references(self):
        valid = flight()
        slow = flight("MU785", total_duration_min=691)
        overnight = flight("MU786", wait=540, total_duration_min=720)
        separate = flight("MU787", separate_tickets=True)
        self.assertTrue(analyzer._is_likely_self_transfer(separate))
        prefs = dict(transfer_policy="direct_only", allow_overnight_transfer=False, allow_self_transfer=False)
        self.assert_references([valid, slow, overnight, separate], prefs, ["MU781"])
        self.assert_references([valid, overnight, separate], dict(prefs, max_total_duration_hours=13), ["MU781"])
        self.assert_references([valid, flight("MU788", total_duration_min=361)],
                               dict(prefs, max_total_duration_hours=6), ["MU781"])
        self.assert_references([valid, slow], dict(direct_only="must", transfer_policy="price_first"),
                               ["MU781", "MU785"])

    def test_g04_elderly_child_risk_averse_and_axis_redeye_hard_gates_enforced_on_no_direct_references(self):
        good = flight()
        missing = flight("MU789", wait=None)
        inverted = flight("MU790", layovers=[{"wait_unverified_reason": "segment_time_inverted"}])
        night = flight("MU791", arrival="03:30")
        for kind in ("elderly", "child"):
            family = dict(direct_only="must", passengers={"adult": 1, kind: 1}, red_eye="accept")
            for bad in (flight("MU792", stops=2), flight("MU793", via=("NRT", "HND")),
                        flight("MU794", wait=100), missing, inverted, night):
                self.assert_references([good, bad], family, ["MU781"])
            self.assert_references([good], dict(family, companion_constraints=["limited_mobility"]), [])
        careful = dict(direct_only="must", trip_nature="meeting")
        self.assertEqual(analyzer.build_travel_profile(careful)["risk_averse"], "high")
        self.assert_references([flight(wait=90), flight("MU795", wait=89), missing, inverted],
                               careful, ["MU781"])
        self.assert_references([good, night, flight("MU796", departure="23:30")],
                               dict(direct_only="must", red_eye="reject"), ["MU781"])

    def test_g05_required_baggage_and_refund_change_eligibility_never_double_relax_under_must_direct(self):
        prefs = dict(direct_only="must", need_baggage="required", max_budget=900, passengers={"adult": 1})
        unknown = flight("MU797")
        _, rejected = self.assert_references([unknown], prefs, [])
        self.assertEqual(rejected[0]["exclude_reason"], "用户设置必须直飞")
        bag = {"baggage": {"included": True, "checked_pieces": 1}}
        fee = dict(amount=100, currency="CNY", fee_unit="per_passenger", itinerary_scope="leg",
                   applicable_to_current_quote=True, included_in_fare=False)
        rows = [
            flight(fare_rules=bag), unknown,
            flight("MU798", extra={"checked_baggage_allowed": False}, has_baggage_info=True),
            flight("MU799", fare_rules=dict(bag, source="国内标准规则推断")),
            flight("MU800", checked_baggage_fee_spec=dict(fee, currency="USD")),
            flight("MU801", checked_baggage_fee_spec=dict(fee, fee_unit="unknown")),
            flight("MU803", checked_baggage_fee_spec=dict(fee, applicable_to_current_quote=False)),
            flight("MU804", checked_baggage_fee_spec=fee),
            flight("MU805", checked_baggage_fee_spec=fee, price=801),
        ]
        result, _ = self.assert_references(rows, prefs, ["MU781", "MU804"])
        self.assertEqual(result["reference_flights"][1]["budget_compare_price"], 900)
        kept, _, summary = analyzer._apply_user_preferences([flight(direct=True)], prefs)
        self.assertEqual(kept, [])
        self.assertFalse(summary["fallback"])
        self.assertEqual(summary["message"], "暂无已确认满足托运要求的方案")
        self.assertTrue(summary["reference_flights"][0]["pending_baggage_confirmation"])

        rules = {"refund": {"allowed": True}, "change": {"allowed": True}}
        eligible = flight(fare_rules=rules, refund_change_offer_matched=True)
        denied = flight("MU806", fare_rules=dict(rules, change={"allowed": False}),
                        refund_change_offer_matched=True)
        refund = dict(direct_only="must", refund_flexibility="required")
        result, _ = self.assert_references([unknown, denied, eligible], refund, ["MU781"])
        self.assertEqual(result["reference_flights"][0]["refund_change_eligibility"]["state"], "eligible")
        self.assert_references([unknown, denied], refund, [])

    def test_g06_existing_direct_candidates_and_roundtrip_pairing_preserve_strict_must_direct_isolation(self):
        prefs = dict(direct_only="must", max_budget=900)
        transfer = flight(stops=0)
        self.assert_references([transfer], prefs, ["MU781"])
        direct = flight("MU807", direct=True)
        kept, _, summary = analyzer._apply_user_preferences([direct, transfer], prefs)
        self.assertEqual(numbers(kept), ["MU807"])
        self.assertFalse(summary["fallback"])
        self.assertEqual(summary["reference_flights"], [])
        self.assert_references([dict(direct, price=950), flight()], prefs, [])
        self.assert_references([dict(direct, price=950), transfer], prefs, [])
        self.assertEqual(analyzer._apply_user_preferences(
            [flight(reference_only=True)], prefs)[2]["reference_flights"], [])

        trip = dict(round_trip=True, direct_only="must")
        outbound = analyzer.analyze_all_flights([direct], user_preferences=trip)
        self.assertEqual(numbers(outbound["roundtrip_candidate_flights"]), ["MU807"])
        inbound, _ = self.assert_references([flight(inbound=True)], dict(trip, direction="return"), ["MU781"])
        paired = analyzer.analyze_round_trip(outbound, inbound, emit_diagnostics=False)
        self.assertEqual(paired["top_combinations"], [])

    def test_g07_untouched_protected_modules_analyzer_ast_locks_and_eof_newlines_hold(self):
        self.assertEqual(len(PROTECTED), 22)
        for path, expected in PROTECTED.items():
            self.assertEqual(digest((ROOT / path).read_bytes().replace(b"\r\n", b"\n")), expected, path)
        for path, count in (("analyzer.py", 7), ("notifier.py", 18), ("main.py", 1)):
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, path)

        # Read the historical contracts as data; do not import their application fixtures.
        r55 = source_tree(55)
        scoped = literal(r55, "SCOPES")[("analyzer.py", None)]
        inspected = literal(r55, "INSPECT")
        inline = next(ast.literal_eval(node) for node in ast.walk(source_tree(60))
                      if isinstance(node, ast.Dict) and any(
                          isinstance(k, ast.Constant) and k.value == "detect_price_anomalies"
                          for k in node.keys))
        r62 = literal(source_tree(62), "SCOPE_HASHES")["analyzer.py"]
        self.assertEqual(tuple(map(len, (scoped, inspected, inline, r62))), (21, 2, 5, 6))
        source = (ROOT / "analyzer.py").read_text(encoding="utf-8")
        functions = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
        for locks in (scoped, inline, r62):
            for name, expected in locks.items():
                segment = ast.get_source_segment(source, functions[name])
                self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), expected, name)
        for name, expected in inspected.items():
            text = inspect.getsource(getattr(analyzer, name))
            self.assertEqual(sha256(text.encode("utf-8")).hexdigest(), expected, name)

    def test_g08_frozen_three_surfaces_and_form_normalization_baselines_stay_exact(self):
        payload = json.loads((ROOT / "tests/fixtures/frozen_email/economy_payload.json").read_text(encoding="utf-8"))
        email = notifier.render_email(deepcopy(payload))[1]
        push = notifier.prepare_push_render(notifier.render_pushplus_sections(deepcopy(payload))).content
        detail = notifier.render_detail_html(deepcopy(payload))
        for text, expected in (
            (email, (53307, "1dd353d2b7bcafc02087957ccccb6661478e20472a22fb3e15dae6a56473ee6b")),
            (push, (5552, "2ac0e80d9f82dbe7ebccf524c0832f09d42d916212b6178316b0b7bcd60574ff")),
            (detail, (54248, "e31b8728b8d0bc05c9bbd4bd99c299aaf6dca7b66674b6c560ec089b1681ffa6")),
        ):
            self.assertEqual(digest(text.encode("utf-8")), expected)
        path = "tests/fixtures/form_normalization_baseline_v1.json"
        frozen = (ROOT / path).read_text(encoding="utf-8")
        self.assertEqual(digest(frozen.encode("utf-8")), PROTECTED[path])
        self.assertEqual(len(json.loads(frozen)["scenarios"]), 11)
