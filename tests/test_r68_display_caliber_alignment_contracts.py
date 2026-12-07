"""R68 display contracts for baggage evidence, carrier class and target prices."""
import ast
import copy
import hashlib
import re
import unittest
from html import unescape
from pathlib import Path
from unittest.mock import patch

import airlines
import analyzer
import config_loader
import domestic_fare_rules as fares
import log_utils
import notifier
import plan_tracker
import price_estimator
import test_notification_contradictions as contradictions
from test_legacy_notification_renderer_retirement import EXPECTED_MAIN_CHAIN_SHA256
from tests import test_baggage_eligibility_and_budget_caliber as baggage
from tests import test_r55_cli_exit_and_telemetry_isolation_contracts as r55
from tests import test_r56_greater_china_rates_and_domestic_airline_code_contracts as r56
from tests import test_r61_price_estimator_missing_price_and_baggage_contracts as r61
from tests import test_r64_internal_source_cache_ledger_migration_contracts as r64
from tests import test_r67_business_team_passenger_authority_contracts as r67


ROOT = Path(__file__).resolve().parents[1]
DAY = "2099-10-01"
RETURN = "2099-10-06"
FAMILY = {"adult": 2, "child": 1, "elderly": 1}
CHILD = {"has_child": True}
BOTH = {"has_child": True, "has_elderly": True}
TAGS = {"家庭友好", "亲子友好", "行李明确"}
COPY = "方案可执行，价格高于理想区间，当前建议观望。"
PROTECTED = {
    "main.py": (178961, "ec8bb6c65fcaa374e9c52ff7753bf8425d88d0eb46fc826464f2b6928b0c9cb3"),
    "airlines.py": (10350, "1332414de9828f713e4b351044f65a4cfb84d59a1db96345fd612548bd4f4552"),
    "price_estimator.py": (24491, "9ee1bf57e6f3279d47ece849cd401d5f495104bc72f56f16c962904024256e8f"),
    "pricing.py": (5055, "fc25cc1d614487ed7d8c13e7881b18f9c132349092aa4b4a77ab76fcbc280390"),
    "companion_constraints.py": (3037, "a8fc8c0a2d72417c3534b4557521a4f5c0a9259b48a60aa2556f49a5aa7b784b"),
    "web_form.py": (129348, "fe4d5b1ba3090812cd3b4037f653a3eedcb265c9f73d9559788964355570f689"),
    "form_structure.py": (54341, "dee1275d4f7ae047edbff1efa32db07dfcd2753bc4659e86a14ce3e52efb5fbe"),
    "form_pages.py": (75710, "9457582a91815293c986d301a9aa23401f3841ef6a57be2ef4863f5cc74b2220"),
    "tests/fixtures/frozen_email/economy_payload.json": (168149, "85ee48c5539020e3cec3e2ec444d9a7f9403c4c259213c7840750c7788eb275b"),
    "tests/test_r49_baggage_and_source_truth_contracts.py": (13764, "1c6db27b2d1484cd3c0fd1197e1f5ae0687fa177370b5ac92128b37aabc20b5e"),
    "test_legacy_notification_renderer_retirement.py": (5537, "a857e99def8d55d03a4589e4ff018071d67bfbc182b90884be4d0f890323edea"),
}


def offer(code="MU", price=1350, *, return_leg=False, night=False, **updates):
    origin, destination, date, number = ("PEK", "PVG", RETURN, f"{code}1302") if return_leg else (
        "PVG", "PEK", DAY, f"{code}1301")
    dep, arr = ("22:30", "23:55") if night else ("10:30", "12:30")
    value = baggage.flight(price, airline=code, airlines=[code], airline_code=code, flight_combo=number,
                           flight_no=number, route_type="domestic", route_summary=f"{origin}-{destination}",
                           departure_airport=origin, arrival_airport=destination, departure_date=date,
                           departure_time=dep, arrival_time=arr, arrival_date=date, stops=0,
                           total_duration_min=120, cabin_class="economy", cabin_code="Y")
    value["segments"][0].update(airline=code, flight_no=number, dep_airport=origin, arr_airport=destination,
                                dep_time=f"{date} {dep}", arr_time=f"{date} {arr}", duration_min=120)
    return {**value, **updates}


def included_rules():
    return {"baggage": {"included": True, "checked_kg": 20}, "applicable_to_current_quote": True}


def visible(raw):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def surfaces(payload):
    return {
        "email": notifier.render_email(payload)[1],
        "pushplus": notifier.prepare_push_render(notifier.render_pushplus_sections(payload)).content,
        "detail": notifier.render_detail_html(payload),
    }


class DisplayAlignmentContracts(baggage.ContractBase):
    def setUp(self):
        super().setUp()
        for target in ("socket.create_connection", "smtplib.SMTP", "smtplib.SMTP_SSL"):
            self.enterContext(patch(target, side_effect=AssertionError("R68 must remain offline")))
        self.enterContext(patch.object(notifier.httpx, "post", side_effect=AssertionError("R68 must remain offline")))
        self.enterContext(patch.object(plan_tracker, "DEFAULT_DATA_DIR", self.root))
        self.enterContext(patch.object(config_loader, "RUNTIME_CONFIG_PATH", self.root / "empty-runtime.yaml"))
        for mod in (analyzer, notifier, log_utils):
            self.enterContext(patch.object(mod, "safe_log", return_value=None))
        self.enterContext(patch.object(notifier, "safe_log_json", return_value=None))

    def notification(self, outbound, inbound=None, *, passengers=None, **limits):
        pax = passengers or {"adult": 1}
        prefs = {"route_type": "domestic", "budget_strategy": "explicit", "passengers": pax, **limits}
        info = {**prefs, "origin": "PVG", "destination": "PEK", "depart_date": DAY}
        sub = {"basic": {"route_type": "domestic"}, "preferences": {"passengers": pax}, "constraints": prefs}
        if inbound is None:
            analysis = analyzer.analyze_all_flights([outbound], hard_constraints=prefs)
        else:
            info.update(round_trip=True, return_date=RETURN)
            out = analyzer.analyze_all_flights([outbound], hard_constraints=prefs, low_price_trip_type="round_trip")
            ret = analyzer.analyze_all_flights([inbound], hard_constraints=prefs, low_price_trip_type="round_trip")
            round_trip = analyzer.analyze_round_trip(out, ret, target_price=limits.get("target_price"),
                                                    max_budget=limits.get("max_budget"), emit_diagnostics=False)
            analysis = {**out, "round_trip_analysis": round_trip}
        self.assertNotIn("error", analysis)
        return notifier.build_notification_payload(analysis, route_info=info, subscription=sub, price_history=[])

    def test_g01_free_baggage_evidence_gate_is_shared(self):
        bad_cases = (
            {"data_source": "juhe", "price_source": "juhe", "fare_rules": {"baggage": {"included": True, "checked_kg": 20}}},
            {"fare_rules": included_rules(), "baggage_applicability": "flight_number_match_only"},
            {"fare_rules": included_rules(), "baggage_offer_matched": False},
            {"fare_rules": {"baggage": {"included": False}}, "checked_baggage_eligibility": {"state": "paid_allowed_known_fee"}},
            {"extra": {"baggage_detail": {"checked": {"is_free": False, "quantity": 1}}}},
            {"fare_rules": {"baggage": {"checked_kg": 20}}},
            {"fare_rules": {"baggage": {"included": "true", "checked_kg": 20}}},
            {"fare_rules": {"baggage": {"included": True, "checked_pieces": 0, "checked_kg": 0}}},
            {"fare_rules": {"baggage": {"included": True, "checked_kg": float("inf")}}},
            {"fare_rules": {"baggage": {"included": 1, "checked_kg": 20}}},
            {"fare_rules": included_rules(), "pending_baggage_confirmation": True},
            {"fare_rules": included_rules(), "checked_baggage_eligibility": {"state": "pending_confirmation"}},
        )
        failures = []
        for code in ("CA", "MU", "HO", "9C", "KN", "OQ"):
            rules = fares.standardize_domestic_fare_rules(offer(code))
            for name, update in enumerate(({"fare_rules": rules}, *bad_cases)):
                for route_type in ("domestic", "international"):
                    flight = offer(code, night=True, route_type=route_type, **update)
                    tags = set(analyzer.make_domestic_tags(copy.deepcopy(flight), {"passenger_profile": BOTH}))
                    clear = notifier._flight_has_baggage_clarity(flight)
                    plan, = notifier._apply_passenger_friendly_to_plans([{"main_flight": flight}], BOTH)
                    plan_tags = set(notifier._tag_parts(plan.get("tags")))
                    found = tags & TAGS | plan_tags & (TAGS | {"亲子·老人友好"})
                    if found or clear:
                        failures.append((code, route_type, name, sorted(found), clear))
        self.assertEqual(failures, [])
        for evidence in (
            {"fare_rules": included_rules()},
            {"applicable_to_current_quote": True,
             "extra": {"baggage_detail": {"checked": {"is_free": True, "quantity": 1}}}},
        ):
            flight = offer(price_source="juhe", data_source="juhe", **evidence)
            tags = set(analyzer.make_domestic_tags(flight, {"passenger_profile": CHILD}))
            self.assertEqual(tags & TAGS, TAGS)
            self.assertTrue(notifier._flight_has_baggage_clarity(flight))
            plan, = notifier._apply_passenger_friendly_to_plans([{"main_flight": flight}], CHILD)
            self.assertTrue({"亲子友好", "行李明确"} <= set(notifier._tag_parts(plan["tags"])))

    def test_g02_baggage_lines_and_card_tags_agree_across_surfaces(self):
        for code in ("CA", "MU", "HO"):
            for roundtrip in (False, True):
                for matched in (False, True):
                    rules = included_rules() if matched else fares.standardize_domestic_fare_rules(offer(code))
                    out = offer(code, fare_rules=copy.deepcopy(rules))
                    ret = offer(code, return_leg=True, fare_rules=copy.deepcopy(rules)) if roundtrip else None
                    payload = self.notification(out, ret, passengers=FAMILY)
                    self.assertTrue(payload["recommended_plans"], (code, roundtrip, matched))
                    plan = payload["recommended_plans"][0]
                    tags = set(notifier._tag_parts(plan.get("tags")))
                    if matched:
                        self.assertIn("行李明确", tags)
                    else:
                        self.assertFalse(TAGS & tags, (code, roundtrip, tags))
                    for channel, raw in surfaces(payload).items():
                        text = visible(raw)
                        self.assertIn(out["flight_combo"], text, channel)
                        if matched:
                            self.assertRegex(text, r"已含(?:托运|[0-9]+件托运)", channel)
                            self.assertIn("行李明确", text, channel)
                        else:
                            self.assertRegex(text, r"权益未确认|支付页需确认", channel)
                            # Inspect actual card/tag rows, not generic profile descriptions.
                            self.assertNotRegex(raw, r"(?:>标签</[^>]+>\s*<[^>]+>|标签[:：])[^<\n]*(?:行李明确|家庭友好|亲子友好)", channel)

    def test_g03_juneyao_class_and_purchase_channels_include_full_service(self):
        self.assertTrue(all("HO" not in table for table in (fares.LCC_AIRLINES, notifier.LCC_AIRLINE_CODES,
                                                           airlines.LCC_CARRIERS, price_estimator.LCC_BAG_FEES)))
        self.assertEqual(fares.FULL_SERVICE["HO"], "吉祥航空")
        self.assertIn("HO", notifier.FULL_SERVICE_AIRLINE_CODES)
        for row in ({"airline": "吉祥航空"}, {"flight_no": "HO1251"}):
            self.assertEqual(fares.airline_code_from_flight(row), "HO")
        flight = offer("HO")
        self.assertNotIn("廉航低价", analyzer.make_domestic_tags(flight, {"price": "high"}))
        self.assertNotIn("含廉航段", notifier._flight_status_tags(flight))
        payload = self.notification(flight, lcc_policy="exclude_lcc")
        self.assertTrue(payload["recommended_plans"])
        rendered = surfaces(payload)
        for channel in ("email", "detail"):
            self.assertIn("优先航司官网", visible(rendered[channel]))
            self.assertNotIn("廉航/特价方案", visible(rendered[channel]))

    def test_g04_juneyao_inference_never_meets_hard_qualification(self):
        flight = offer("HO")
        flight["fare_rules"] = fares.standardize_domestic_fare_rules(flight)
        self.assertIs(flight["fare_rules"]["baggage"]["included"], True)
        for evaluate in (analyzer.evaluate_checked_baggage_eligibility, analyzer.evaluate_refund_change_eligibility):
            result = evaluate(flight, route_type="domestic")
            self.assertEqual((result["state"], result["subreason"]), ("pending_confirmation", "domestic_rule_inferred"))
        _, _, summary = analyzer._apply_user_preferences([flight], {"route_type": "domestic", "need_baggage": True,
                                                                    "refund_flexibility": "required"})
        self.assertTrue(summary["reference_flights"], summary)
        self.assertRegex(notifier._pushplus_baggage_line_for_flight(flight), r"权益未确认|支付页需确认")
        matched = offer("HO", fare_rules={**included_rules(), "refund": {"allowed": True},
                                         "change": {"allowed": True}})
        self.assertEqual(analyzer.evaluate_checked_baggage_eligibility(matched)["state"], "included_in_fare")
        self.assertEqual(analyzer.evaluate_refund_change_eligibility(matched)["state"], "eligible")

    def test_g05_above_target_policy_helpers_agree(self):
        for invalid in (None, 0, -100, float("nan"), float("inf"), True):
            advice = analyzer.price_tolerance_advice(1350, 1000, 100, invalid)
            self.assertEqual((advice["level"], advice["label"]), ("above_target", COPY))
            flight = offer(execution_risk={"level": "low"}, price_advice=advice, fare_verification={"level": "verified"})
            for risk, fare, grade in (("low", "verified", "B"), ("medium", "verified", "B"), ("high", "verified", "C"),
                                       ("low", "mismatch", "C")):
                flight.update(execution_risk={"level": risk}, fare_verification={"level": fare})
                decision = analyzer.calc_execution_grade(flight)
                self.assertEqual((decision["grade"], decision["label"]),
                                 (grade, f"B级 - {COPY}" if grade == "B" else "C级 - 仅供参考"))
                if grade == "B":
                    lines = notifier._execution_advice_lines(flight)
                    self.assertIn(COPY, lines)
                    self.assertIn("若刚需出行，请先点击链接核实支付页最终价、托运行李和联程票规。", lines)
                    self.assertNotIn("后再购买", "".join(lines))
            budget = analyzer.evaluate_purchase_budget(1350, 1000, invalid)
            display = analyzer.generate_decision_summary(1350, 1000, invalid)
            self.assertEqual((display["price_judgment"], display["conclusion"]), ("高于理想区间", COPY))
            executable = analyzer.build_execution_advice(1350, 1350, 1418, 1000, invalid, budget_decision=budget)
            self.assertEqual(executable, {"label": "当前建议观望", "conclusion": COPY, "summary": COPY,
                                         "condition": "理想入手价≤¥1,000（刚需出行请先核实支付页最终价、托运行李与票规）"})
            for policy in (budget, None):
                self.assertEqual(notifier._payload_price_policy_decision(1350, 1350, 1418, 1000, invalid, budget_decision=policy),
                                 {"conclusion": COPY, "reason": COPY, "push_type_hint": None})
            self.assertEqual(notifier._human_recommendation_text(flight, {"target_price": 1000, "max_budget": invalid}), COPY)
            self.assertEqual(notifier._human_recommendation_text(offer(), {"target_price": 1000, "max_budget": invalid}), COPY)
            self.assertEqual(notifier._combo_human_recommendation({"total_price": 1350}, {"target_price": 1000, "max_budget": invalid}), COPY)

    def test_g06_above_target_all_surfaces_and_nearby_budget_invariants(self):
        single = self.notification(offer(), target_price=1000, price_tolerance=100, max_budget=None)
        round_trip, _ = contradictions.NotificationContradictionsTest._roundtrip_advice_payload(None)
        for payload in (single, round_trip):
            self.assertTrue(payload["recommended_plans"])
            self.assertEqual(payload["recommendation"], COPY)
            self.assertEqual(payload["execution_advice"]["conclusion"], COPY)
            self.assertEqual(payload["execution_advice"]["summary"], COPY)
            for channel, raw in surfaces(payload).items():
                text = visible(raw)
                self.assertRegex(text, r"当前判断[:：]\s*" + re.escape(COPY), channel)
                for forbidden in ("超出最高预算", "不满足购买条件", "可以购买前验证", "可验证购买", "建议确认后购买",
                                  "低价线索 | 需验证 | 非直接购买"):
                    self.assertNotIn(forbidden, text, channel)
        within, _ = contradictions.NotificationContradictionsTest._roundtrip_advice_payload(10000)
        over, _ = contradictions.NotificationContradictionsTest._roundtrip_advice_payload(8000)
        near = self.notification(offer(price=1030), target_price=1000, price_tolerance=100)
        self.assertEqual(within["recommendation"], "可以购买前验证")
        self.assertEqual(near["recommendation"], "可以购买前验证")
        self.assertTrue(over["budget_gap"]["is_over_budget"])
        self.assertIn("不满足购买条件", over["recommendation"])


class TestTrack4Guards(unittest.TestCase):
    def test_g07_existing_byte_eof_ast_and_handoff_guards_hold(self):
        for name, expected in PROTECTED.items():
            raw = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), expected, name)
        for name, count in (("analyzer.py", 7), ("notifier.py", 18), ("domestic_fare_rules.py", 1)):
            raw = (ROOT / name).read_text(encoding="utf-8")
            self.assertEqual(len(raw) - len(raw.rstrip("\n")), count, name)
        self.assertEqual(len(r55.SCOPES[("analyzer.py", None)]), 21)
        self.assertEqual(len(r55.INSPECT), 2)
        self.assertEqual(len(r56.EXTRA_SCOPES[("domestic_fare_rules.py", None)]), 5)
        self.assertEqual(len(r61.NOTIFIER_SCOPES), 7)
        source = (ROOT / "notifier.py").read_text(encoding="utf-8")
        functions = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
        for name, expected in (EXPECTED_MAIN_CHAIN_SHA256 | r61.NOTIFIER_SCOPES).items():
            self.assertEqual(hashlib.sha256(ast.get_source_segment(source, functions[name]).encode("utf-8")).hexdigest(), expected, name)
        r56.TestTrack4Guards("test_g09_protected_files_scoped_ast_locks_and_module_constants_are_exact").debug()
        r67.FrozenContracts("test_g07_protected_lf_bytes_eof_and_r63_r64_r66_guards_are_exact").debug()

    def test_g08_frozen_surfaces_and_normal_roundtrip_stay_exact(self):
        r64.TestTrack4Guards("test_g08_frozen_three_carriers_and_normal_roundtrip_baseline_remain_exact").debug()


if __name__ == "__main__":
    unittest.main()
