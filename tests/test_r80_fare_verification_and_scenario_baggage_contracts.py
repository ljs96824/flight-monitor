"""R80: distinguish a quoted fare entitlement from a preference or an inference."""

import ast
import json
import logging
import os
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
import domestic_fare_rules
import main
import notifier
import plan_tracker
import storage
import web_form
from test_legacy_notification_renderer_retirement import EXPECTED_MAIN_CHAIN_SHA256
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r68_display_caliber_alignment_contracts as display
from tests import test_return_phase_processing as returns
from werkzeug.datastructures import MultiDict


ROOT = Path(__file__).resolve().parents[1]
PROTECTED = {
    "main.py": (196457, "ae3748487c3744fdb44afbf33fe95442fb588d719c7364254dca6cf464511c26"),
    "web_form.py": (132908, "e069aa03472332ab67689e491b8cbe48ad2d4e770d648385b9738b229fc536e9"),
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
    "delivery_receipts.py": (28106, "e0a56bdaa8c5788a27422785eb99489af247537435d3122fae39d19b10e9221d"),
    "subscription_preflight.py": (5492, "e59793ca54c205fd0328b3dd5d1a76432acd5b8358a1549d8d4e3c774226a8c6"),
    "api_usage.py": (28180, "2c4095d440d64fb2d6e5081db03d50780016d7d81cdbb5a8ffaf20ec9bc96b7b"),
    "config_loader.py": (8088, "198f15c61fc21a7a04c4b0974dbf0a2d42ff6ab6c26426d531e2e14311dc52a0"),
    "runtime_backup.py": (47264, "9f59777ef37c2b3192d845bac1f9c3dccd35f91dc24505ce80e07801e27322cb"),
    "runtime_restore.py": (37529, "d966fc00cc9be36a3aa6afae99f94a8b1602485de7ab7a8b0dbbe903aa2f22e1"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "tests/fixtures/form_normalization_baseline_v1.json": (180179, "88172833002fbe747b289848341a85d4c23470070339a4775ce2f61f183a2fd9"),
}
ANALYZER_LOCKS = {
    "evaluate_checked_baggage_eligibility": "25ab82bbc6a82e51276c9670dbaf1550d048890acb15810f8c71a9a2940f423c",
    "has_verified_free_checked_baggage": "dc0db1b89d44dbfb2118f68421315367338f63148c059b8639e3eacd96a60319",
    "evaluate_refund_change_eligibility": "dbd08e494a6063a56d36ed542e224fde40e661e5192f3411a9eeef3c53f08dd7",
    "travel_profile_explanation": "0e41b288f8a8c0e586495809d612500186cc00960b27ed7d0a8e0e15f92afe27",
    "make_domestic_tags": "ae54c64245e8a2678617e3c6094d7176792ab74a4ed40e18aad988f0732426a0",
}
REQUIRED = {"baggage": "required"}
PENDING = "托运行李规则待确认，购买前请核实"
EXCLUDED = "不含免费托运行李，需额外购买"


def digest(raw):
    return len(raw), sha256(raw).hexdigest()


def inferred(code="MU", *, inbound=False):
    f = display.offer(code, return_leg=inbound)
    f["fare_rules"] = domestic_fare_rules.standardize_domestic_fare_rules(f)
    return f


def verified(*, inbound=False):
    return display.offer(return_leg=inbound, fare_rules=display.included_rules(),
                         applicable_to_current_quote=True, refundable=True, changeable=True)


def paid():
    return baggage.paid_flight(150, route_type="international", applicable_to_current_quote=True,
                               fare_rules={"baggage": {"included": False, "extra_bag_price": 150}})


def verify_bag(bag):
    f = {"route_type": "international", "fare_rules": {"baggage": bag}}
    return analyzer.verify_fare_rules(f, REQUIRED)


class FareEvidenceContracts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, NO_LIVE_API="1"))
        for target in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError("R80 must remain offline")))
        self.enterContext(patch.object(notifier.httpx, "post", side_effect=AssertionError("R80 must remain offline")))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", root / "plans"))
        self.enterContext(patch.object(storage, "DB_PATH", root / "prices.db"))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", root / "runtime.yaml"))

    def test_g01_verify_fare_rules_prioritizes_explicit_baggage_exclusion_and_zero_allowance_over_positive_specs(self):
        for bag in (
            {"included": False, "checked_kg": 20, "checked_pieces": 1},
            {"included": False, "checked_kg": 23},
            {"included": False, "checked_pieces": 2},
            {"included": True, "checked_kg": 0, "checked_pieces": 0},
            {"included": True, "checked_kg": 0},
        ):
            self.assertEqual(verify_bag(bag), dict(level="mismatch", label="票规需确认",
                                                   matches=[], issues=[EXCLUDED]), bag)
        for bag, amount in (
            ({"included": True, "checked_kg": 23, "checked_pieces": 1}, "23kg/1件"),
            ({"included": True}, "标准kg/1件"),
            ({"included": None, "checked_kg": 20, "checked_pieces": 1}, "20kg/1件"),
            ({"included": None, "checked_kg": 20, "checked_pieces": 0}, "20kg/1件"),
        ):
            f = {"route_type": "international", "fare_rules": {"baggage": bag}}
            before = deepcopy(f)
            self.assertEqual(analyzer.verify_fare_rules(f, REQUIRED),
                             dict(level="full", label="票规完全匹配", matches=["含托运行李 " + amount], issues=[]))
            self.assertEqual(f, before)
        for carrier, cabin in (("CA", "Y"), ("KN", "Z")):
            f = {"route_type": "domestic", "airline": carrier, "flight_no": carrier + "1234", "cabin_code": cabin}
            result = analyzer.verify_fare_rules(f, REQUIRED)
            self.assertEqual(f["fare_rules"]["source"], "国内标准规则推断")
            self.assertIn("国内标准规则推断，具体条款以支付页为准", result["matches"])
            if carrier == "CA":
                self.assertIn("含托运行李 20kg/1件", result["matches"])
            else:
                self.assertEqual(result["issues"], [EXCLUDED])

    def test_g02_verify_fare_rules_rejects_non_boolean_included_and_non_finite_or_boolean_allowances_without_type_error(self):
        for bag in (
            {"included": "false", "checked_kg": 20, "checked_pieces": 1},
            {"included": 0, "checked_kg": 20},
            {"included": "true", "checked_kg": 20},
            {"included": 1, "checked_kg": 20},
            {"included": None, "checked_pieces": True},
            {"included": None, "checked_kg": float("inf")},
            {"included": None, "checked_kg": float("nan")},
            {"checked_kg": False},
        ):
            result = verify_bag(bag)
            self.assertEqual(result["matches"], [], bag)
            self.assertEqual(result["issues"], [PENDING], bag)
        try:
            result = verify_bag({"included": None, "checked_kg": "20"})
        except TypeError as exc:
            self.fail(str(exc))
        self.assertEqual((result["matches"], result["issues"]), ([], [PENDING]))

    def test_g03_snapshot_fare_status_requires_quote_bound_free_baggage_across_required_and_unknown_modes(self):
        cases = [inferred(code) for code in ("CA", "MU", "HO")]
        for marker in ({"baggage_offer_matched": False},
                       {"baggage_applicability": "flight_number_match_only"},
                       {"price_source": "juhe", "data_source": "juhe"}):
            f = baggage.flight(route_type="international", departure_date=display.DAY, fare_rules={
                "baggage": {"included": True, "checked_kg": 20}}, **marker)
            f["segments"][0].update(dep_time=display.DAY + " 13:00", arr_time=display.DAY + " 15:30")
            cases.append(f)
        for mode in ("required", "unknown"):
            for f in cases:
                prefs = {"route_type": f["route_type"], "baggage": mode}
                analysis = analyzer.analyze_all_flights([deepcopy(f)], hard_constraints=prefs)
                # A hard constraint can route an unverified quote to reference-only.
                pool = analysis.get("all_flights") or analysis.get("reference_flights")
                self.assertTrue(pool, (mode, f["flight_combo"]))
                status = notifier._snapshot_fare_status(pool[0])
                self.assertEqual(status, "行李待确认", (mode, f["flight_combo"]))
                self.assertNotIn(status, ("已确认含托运行李", "票规完全匹配"))
            f = verified()
            f["fare_verification"] = analyzer.verify_fare_rules(f, {"baggage": mode})
            self.assertEqual(notifier._snapshot_fare_status(f), "已确认含托运行李")
            f["fare_rules"]["refund"] = {"allowed": False}
            f["refundable"] = False
            f["fare_verification"] = analyzer.verify_fare_rules(f, {"baggage": mode, "refund_flexibility": "required"})
            self.assertTrue(f["fare_verification"]["issues"])
            self.assertIn(notifier._snapshot_fare_status(f), ("票规部分匹配", "票规需确认"))

    def test_g04_snapshot_fare_status_marks_quote_proven_paid_or_prohibited_baggage_and_aligns_r45_refund_clarity_tag(self):
        prohibited = baggage.flight(route_type="international", applicable_to_current_quote=True,
                                    fare_rules={"baggage": {"included": False, "checked_baggage_allowed": False}})
        for mode in ("required", "unknown"):
            for f in (paid(), deepcopy(prohibited)):
                f["fare_verification"] = analyzer.verify_fare_rules(f, {"baggage": mode})
                self.assertEqual(notifier._snapshot_fare_status(f), "不含免费托运行李")
            unscoped = paid()
            del unscoped["checked_baggage_fee_spec"]
            unscoped["fare_verification"] = analyzer.verify_fare_rules(unscoped, {"baggage": mode})
            self.assertEqual(notifier._snapshot_fare_status(unscoped), "行李待确认")

        unmatched = dict(verified(), refund_change_offer_matched=False)
        for f in (inferred("CA"), inferred("MU"), inferred("HO"), unmatched):
            self.assertFalse(notifier._flight_has_refund_clarity(f))
            plan, = notifier._apply_passenger_friendly_to_plans(
                [{"main_flight": f, "tags": "退改清晰 | 白天直飞"}], display.BOTH)
            self.assertNotIn("退改清晰", plan["tags"])
            self.assertNotIn("退改信息更清楚", plan["friendly_reason"])
            if f is unmatched:
                self.assertIn("退改条款请以支付页核实为准", plan["friendly_reason"])
        f = verified()
        self.assertTrue(notifier._flight_has_refund_clarity(f))
        plan, = notifier._apply_passenger_friendly_to_plans([{"main_flight": f}], display.BOTH)
        self.assertIn("退改清晰", plan["tags"])
        self.assertIn("退改信息更清楚", plan["friendly_reason"])
        self.assertTrue(notifier._flight_has_refund_clarity(dict(f, refundable=False)))

    def test_g05_recommendation_basis_and_scenario_fallback_gate_baggage_clear_claims_on_verified_evidence(self):
        cross = dict(verified(), baggage_applicability="flight_number_match_only")
        for scenarios in (["family"], ["tourism", "family"], ["family_visit"], ["elderly", "family_visit"]):
            profile = analyzer.build_travel_profile({"travel_scenarios": scenarios})
            bare = analyzer.build_recommendation_basis(profile)
            self.assertNotRegex(bare["recommendation_text"], "行李明确|行李充足")
            for f, clear in ((None, False), (inferred(), False), (cross, False), (paid(), False), (verified(), True)):
                legs = [] if f is None else [f]
                analysis = {"recommendations": [{"flight": leg} for leg in legs], "travel_profile": profile}
                wrapped, explanation = notifier._payload_travel_profile(analysis, {})
                basis = analyzer.build_recommendation_basis(profile, primary_flights=legs)
                fallback = notifier._scenario_recommendation_text(explanation, wrapped, recommendation_basis=None)
                self.assertEqual(basis["recommendation_text"], fallback)
                self.assertEqual(analyzer.build_recommendation_basis(deepcopy(wrapped))["recommendation_text"], fallback)
                if clear:
                    self.assertIn("行李明确", fallback)
                else:
                    self.assertNotRegex(fallback, "行李明确|行李充足")
                    self.assertIn("支付页核实", fallback)
        for f in (dict(verified(), stops=1), dict(verified(), departure_time="23:10")):
            text = analyzer.build_recommendation_basis(
                analyzer.build_travel_profile({"travel_scenarios": ["tourism", "family"]}),
                primary_flights=[f])["recommendation_text"]
            self.assertIn("已确认含免费托运", text)
            self.assertNotIn("白天直飞", text)

    def notification(self, outbound, inbound, override):
        scenarios = ["tourism", "family"]
        prefs = {"route_type": "domestic", "budget_strategy": "explicit", "baggage": "unknown",
                 "passengers": dict(display.FAMILY), "travel_scenarios": ["personal"] if override else scenarios}
        route = {**prefs, "origin": "PVG", "destination": "PEK", "depart_date": display.DAY}
        sub = {"basic": {"route_type": "domestic"}, "preferences": {"passengers": dict(display.FAMILY)},
               "soft_preferences": {"travel_scenarios": scenarios}, "constraints": prefs}
        analysis = analyzer.analyze_all_flights([outbound], hard_constraints=prefs,
                                                low_price_trip_type="round_trip" if inbound else None)
        self.assertNotIn("error", analysis)
        if inbound:
            route.update(round_trip=True, return_date=display.RETURN)
            ret = analyzer.analyze_all_flights([inbound], hard_constraints=prefs, low_price_trip_type="round_trip")
            self.assertNotIn("error", ret)
            analysis["round_trip_analysis"] = analyzer.analyze_round_trip(analysis, ret, emit_diagnostics=False)
            self.assertTrue(analysis["round_trip_analysis"]["top_combinations"])
        if override:
            self.assertEqual(analysis["travel_profile"]["scenarios"], ["personal"])
        payload = notifier.build_notification_payload(analysis, route_info=route, subscription=sub, price_history=[])
        self.assertEqual(payload["travel_profile"]["scenarios"], scenarios)
        self.assertTrue(payload["recommended_plans"])
        return payload

    def test_g06_notification_payload_and_three_surfaces_stay_consistent_across_oneway_roundtrip_and_subscription_override(self):
        for name, value in (("get_last_push_price", None), ("get_last_push_snapshot", None), ("track_plan_status", {})):
            self.enterContext(patch.object(notifier, name, return_value=value))
        for module in (notifier, analyzer):
            self.enterContext(patch.object(module, "datetime", baggage.FixedDatetime))
        for out, ret, override, clear in (
            (inferred(), None, False, False),
            (verified(), inferred(inbound=True), False, False),
            (inferred(), None, True, False),
            (verified(), None, False, True),
            (verified(), verified(inbound=True), False, True),
            (verified(), None, True, True),
        ):
            payload = self.notification(out, ret, override)
            plan = payload["recommended_plans"][0]
            texts = (payload["scenario_recommendation"], payload["recommendation_basis"]["recommendation_text"])
            if clear:
                for text in texts:
                    self.assertIn("行李明确", text)
                for tag in ("行李明确", "退改清晰"):
                    self.assertIn(tag, notifier._tag_parts(plan["tags"]))
            else:
                for text in (*texts, plan["tags"], plan.get("friendly_reason", "")):
                    self.assertNotRegex(text, "行李明确|行李充足|退改清晰")
            profile = payload["travel_profile"]
            encoded = json.dumps(profile, sort_keys=True)
            self.assertEqual(encoded, json.dumps(dict(profile), sort_keys=True))
            self.assertNotIn("_plan_verification", encoded)
            for channel, raw in display.surfaces(payload).items():
                visible = display.visible(raw)
                self.assertIn(out["flight_combo"], visible, channel)
                if clear:
                    self.assertIn("行李明确", visible, channel)
                    self.assertIn("退改清晰", visible, channel)
                else:
                    # Weight descriptions are preferences, not factual claims about this plan.
                    for claim in ("该方案白天直飞、行李明确", "该方案优先考虑白天直飞、行李明确", "该方案更重视行李明确",
                                  "该方案直飞、白天到达、行李充足", "该方案已确认含免费托运", "该方案直飞、白天到达、行李明确"):
                        self.assertNotIn(claim, visible, channel)

    def test_g07_untouched_protected_modules_ast_locks_and_trailing_newlines_hold(self):
        self.assertEqual(len(PROTECTED), 22)
        for rel, expected in PROTECTED.items():
            self.assertEqual(digest((ROOT / rel).read_bytes().replace(b"\r\n", b"\n")), expected, rel)
        for rel, count in (("analyzer.py", 7), ("notifier.py", 18), ("main.py", 1)):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(len(text) - len(text.rstrip("\n")), count, rel)
        self.assertEqual(len(EXPECTED_MAIN_CHAIN_SHA256), 4)
        for rel, locks in (("analyzer.py", ANALYZER_LOCKS), ("notifier.py", EXPECTED_MAIN_CHAIN_SHA256)):
            text = (ROOT / rel).read_text(encoding="utf-8")
            functions = {node.name: node for node in ast.parse(text).body if isinstance(node, ast.FunctionDef)}
            for name, expected in locks.items():
                segment = ast.get_source_segment(text, functions[name])
                self.assertEqual(sha256(segment.encode("utf-8")).hexdigest(), expected, name)

    def test_g08_frozen_three_surfaces_form_baselines_and_normal_roundtrip_baseline_stay_exact(self):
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
                form = MultiDict((key, str(item)) for key, value in case["form_input"].items()
                                 for item in (value if isinstance(value, list) else [value]))
                form["form_page"] = page
                actual = main.normalize_subscription(web_form.build_subscription(form))
                self.assertEqual(actual, case["normalized_subscription"], (name, page))
        result = unittest.TestResult()
        unittest.TestSuite([returns.ReturnPhaseProcessingTest("test_normal_roundtrip_baseline")]).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual((result.testsRun, result.skipped), (1, []))
